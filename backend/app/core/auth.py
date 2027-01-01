from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import secrets
import weakref
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal

import jwt
from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt.exceptions import PyJWTError as JWTError
from passlib.context import CryptContext
from sqlalchemy import delete, func, select
from sqlalchemy.exc import (
    DisconnectionError,
    IntegrityError,
    InterfaceError,
    OperationalError,
    TimeoutError as SQLAlchemyTimeout,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.api_key_scope import enforce_key_scope, enforce_person_scope, printer_refusal
from backend.app.core.auth_lifetime import (
    FrozenAuthority,
    VerifiedOutcome,
    binding,
    binding_conditions,
    capture_account,
    capture_ephemeral,
    capture_key,
    check_side,
    guard_accounts,
    refused,
    stage_session,
    utc_naive,
    utcnow,
    validate_captured,
)
from backend.app.core.auth_runtime import auth_runtime
from backend.app.core.database import async_session, get_db
from backend.app.core.permissions import Permission
from backend.app.core.remote_arrival import arrived_remote
from backend.app.core.remote_gate import ONLY_AT_HOME, Asks, asking
from backend.app.models.api_key import APIKey
from backend.app.models.auth_ephemeral import AuthEphemeralToken, TokenType
from backend.app.models.auth_session import AuthSession
from backend.app.models.group import Group, user_groups
from backend.app.models.settings import Settings
from backend.app.models.user import User

logger = logging.getLogger(__name__)

AUTH_DATABASE_FAILURES = (
    OperationalError,
    InterfaceError,
    DisconnectionError,
    SQLAlchemyTimeout,
    TimeoutError,
    OSError,
)


@asynccontextmanager
async def _auth_database_errors():
    """Only auth infrastructure failures are retryable, never handler bugs."""
    try:
        yield
    except AUTH_DATABASE_FAILURES as exc:
        raise HTTPException(
            status_code=503, detail="Authentication temporarily unavailable", headers={"Retry-After": "5"}
        ) from exc


async def get_auth_db(db: Annotated[AsyncSession, Depends(get_db)]) -> AsyncIterator[AsyncSession]:
    """Keep the existing request DB owner while mapping auth-route outages."""
    async with _auth_database_errors(), auth_runtime.operation():
        auth_runtime.track_transaction(db)
        yield db


_api_key_gates: weakref.WeakKeyDictionary[Any, tuple[asyncio.BoundedSemaphore, asyncio.BoundedSemaphore]] = (
    weakref.WeakKeyDictionary()
)
_api_key_tasks: set[asyncio.Task] = set()


def _key_gates() -> tuple[asyncio.BoundedSemaphore, asyncio.BoundedSemaphore]:
    loop = asyncio.get_running_loop()
    gates = _api_key_gates.get(loop)
    if gates is None:
        # Allow a normal 10-operator burst to wait behind four physical hash
        # workers; beyond that, reject quickly instead of growing futures.
        gates = (asyncio.BoundedSemaphore(16), asyncio.BoundedSemaphore(4))
        _api_key_gates[loop] = gates
    return gates


# Password hashing
# Use pbkdf2_sha256 instead of bcrypt to avoid 72-byte limit and passlib initialization issues
# pbkdf2_sha256 is a secure password hashing algorithm without bcrypt's limitations
pwd_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")


_JWT_SECRET_MIN_LEN = 32
"""Minimum length (characters) for an HS256 signing secret.

HS256 is HMAC-SHA256 – RFC 7518 §3.2 mandates a key at least as long as
the hash output (256 bits = 32 bytes). Below that the JWT signature
collapses to brute-force territory, which is what PYSEC-2025-183 /
CVE-2025-45768 flags pyjwt for (the CVE is disputed and the supplier
correctly places the responsibility on the application – that's here).

Applied to both code paths:

- ``JWT_SECRET_KEY`` env var: rejected at startup if shorter (hard fail
  with an actionable error so a self-hosted operator can fix it and
  restart).
- ``.jwt_secret`` file: rejected on read (already enforced); the
  generator uses ``secrets.token_urlsafe(64)`` which produces ~86 chars
  of base64url, well above the floor.
"""


def _get_jwt_secret() -> str:
    """Get the JWT secret key from environment, file, or generate a new one.

    Priority:
    1. JWT_SECRET_KEY environment variable
    2. .jwt_secret file in data directory
    3. Generate new random secret and save to file

    Returns:
        The JWT secret key
    """
    # 1. Check environment variable first
    env_secret = os.environ.get("JWT_SECRET_KEY")
    if env_secret:
        if len(env_secret) < _JWT_SECRET_MIN_LEN:
            raise RuntimeError(
                f"JWT_SECRET_KEY is too short ({len(env_secret)} chars; minimum {_JWT_SECRET_MIN_LEN}). "
                "HS256 requires a 256-bit key (RFC 7518 §3.2 / CVE-2025-45768). "
                'Generate one with: python -c "import secrets; print(secrets.token_urlsafe(64))"'
            )
        logger.info("Using JWT secret from JWT_SECRET_KEY environment variable")
        return env_secret

    # 2. Check for secret file in data directory
    # Shared resolver in ``paths.py`` so DATA_DIR fallback stays in lockstep
    # with ``encryption.py`` (.mfa_encryption_key sibling file).
    from backend.app.core.paths import resolve_data_dir

    data_dir = resolve_data_dir()
    secret_file = data_dir / ".jwt_secret"

    if secret_file.exists():
        try:
            secret = secret_file.read_text().strip()
            if secret and len(secret) >= _JWT_SECRET_MIN_LEN:
                logger.info("Using JWT secret from %s", secret_file)
                return secret
        except OSError as e:
            logger.warning("Failed to read JWT secret file: %s", e)

    # 3. Generate new random secret
    new_secret = secrets.token_urlsafe(64)

    # Try to save it
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        # Note: CodeQL flags this as "clear-text storage of sensitive information" but this is
        # intentional and secure - JWT secrets must be readable by the app, we set 0600 permissions,
        # and this is standard practice for self-hosted applications (same as .env files).
        secret_file.write_text(new_secret)  # nosec B105
        # Restrict permissions (owner read/write only)
        secret_file.chmod(0o600)
        logger.info("Generated new JWT secret and saved to %s", secret_file)
    except OSError as e:
        logger.warning(
            "Could not save JWT secret to file (%s). "
            "Secret will be regenerated on restart, invalidating existing tokens. "
            "Set JWT_SECRET_KEY environment variable for persistence.",
            e,
        )

    return new_secret


# JWT settings
SECRET_KEY = _get_jwt_secret()
ALGORITHM = "HS256"

# Access token TTL — short by design. Sliding-session refresh tokens cover the
# "stay logged in" UX so reducing the access-token exposure window is free.
# Previously 60 * 24 (24h, §18.4 M-2); dropped to 60 min once /auth/refresh
# landed (§18.14 sliding session) because a leaked access token now expires
# within an hour instead of a day.
ACCESS_TOKEN_EXPIRE_MINUTES = 60

# Refresh token TTL — picks between two values based on the login-time
# `remember_me` flag. Without remember-me the refresh is a session cookie
# (no cookie Max-Age → dies when the browser closes), capped on the DB side
# to 12 h so an overnight closed-but-resumed session still needs re-login.
# With remember-me, 30 days matches OWASP recommended refresh TTL and both
# the cookie Max-Age and DB exp stretch to that.
REFRESH_TOKEN_EXPIRE_DAYS_REMEMBER = 30
# A day rather than half of one. Without "remember me" the session is meant to
# end when the user stops using BamDude — but 12 h lands mid-shift for anyone
# who signs in at the start of a working day, which reads as a random logout
# rather than as the choice they made at the login form.
REFRESH_TOKEN_EXPIRE_HOURS_SESSION = 24

# How long after a refresh token is consumed a second presentation is still
# treated as one client racing itself rather than as a replay. Short on purpose:
# the collision it forgives happens within milliseconds (tabs sharing a token
# reach the same proactive-refresh deadline together), so seconds are already
# generous, and every second widens the window in which a stolen cookie escapes
# family revocation.
REFRESH_REUSE_GRACE_SECONDS = 10
REFRESH_TOKEN_COOKIE_NAME = "bamdude_refresh"
# The refresh cookie is only ever sent on these paths — narrows the CSRF
# surface and keeps unrelated routes from seeing the cookie in their logs.
REFRESH_TOKEN_COOKIE_PATH = "/api/v1/auth"

# Admin-configurable ceiling on effective session lifetime (#1706, adapted).
# Upstream clamps the 24 h ACCESS token; our access token is deliberately short
# (1 h) and auto-refreshes, so the real session lifetime is the REFRESH token
# TTL. The ceiling therefore clamps the refresh TTL (+ its cookie Max-Age) at
# login and rotation. 720 h (30 d) matches remember-me + the Pydantic le=720
# bound; default 720 preserves existing remember-me sessions on upgrade.
SESSION_MAX_HOURS_HARD_CEILING = 720
SESSION_MAX_HOURS_DEFAULT = 720


async def resolve_session_max_hours(db: AsyncSession) -> int:
    """Resolve the admin-set session-lifetime ceiling in hours (#1706).

    Reads ``session_max_hours`` from the settings table, clamps to
    [1, HARD_CEILING], and falls back to DEFAULT on a missing/blank/
    unparseable/<1 value. DB errors are NOT caught — a broken DB must abort
    login rather than silently change the session lifetime.
    """
    result = await db.execute(select(Settings).where(Settings.key == "session_max_hours"))
    row = result.scalar_one_or_none()
    if row is None or not row.value:
        return SESSION_MAX_HOURS_DEFAULT
    try:
        hours = int(row.value)
    except (TypeError, ValueError):
        return SESSION_MAX_HOURS_DEFAULT
    if hours < 1:
        return SESSION_MAX_HOURS_DEFAULT
    return min(hours, SESSION_MAX_HOURS_HARD_CEILING)


# HTTP Bearer token
security = HTTPBearer(auto_error=False)

# --- Slicer download tokens ---
# Short-lived, resource-bound tokens for slicer protocol handlers that can't
# send auth headers. Stored in AuthEphemeralToken (token_type=SLICER_DOWNLOAD) so
# they survive server restarts and work in multi-worker deployments (§18.4 M-3).
# Whether redeeming one spends it is the ENDPOINT's choice, made at verify time
# — see ``verify_slicer_download_token``; the stored row is the same either way.
SLICER_TOKEN_EXPIRE_MINUTES = 5


async def create_slicer_download_token(resource_type: str, resource_id: int, *, authority: FrozenAuthority):
    return await _mint_ephemeral(
        authority,
        TokenType.SLICER_DOWNLOAD,
        timedelta(minutes=SLICER_TOKEN_EXPIRE_MINUTES),
        nonce=f"{resource_type}:{resource_id}",
    )


async def verify_slicer_download_token(token, resource_type, resource_id, *, single_use=True):
    try:
        await resolve_ephemeral_authority(
            token, TokenType.SLICER_DOWNLOAD, resource_key=f"{resource_type}:{resource_id}", consume=single_use
        )
        return True
    except HTTPException as exc:
        if exc.status_code == 401:
            return False
        raise


# --- Camera stream tokens ---
# Reusable (not single-use) tokens for MJPEG stream / snapshot endpoints that
# are loaded by <img>/<video> tags — those can't send Authorization headers,
# so the frontend obtains a token and appends ?token=... to the URL. Stored
# in AuthEphemeralToken (token_type=CAMERA_STREAM) for multi-worker safety
# and restart persistence (§18.4 M-3).
CAMERA_STREAM_TOKEN_EXPIRE_MINUTES = 60


async def create_camera_stream_token(*, authority: FrozenAuthority):
    return await _mint_ephemeral(
        authority,
        TokenType.CAMERA_STREAM,
        timedelta(minutes=CAMERA_STREAM_TOKEN_EXPIRE_MINUTES),
        required_permissions=(Permission.CAMERA_VIEW.value,),
    )


async def verify_camera_stream_token(token, *, printer_id=None, request=None):
    try:
        principal = await resolve_ephemeral_authority(
            token, TokenType.CAMERA_STREAM, required_permissions=(Permission.CAMERA_VIEW.value,), printer_id=printer_id
        )
        remember_live_authority(
            request,
            JWTAuthority(principal.user, frozenset(), False, principal.capture),
            (Permission.CAMERA_VIEW.value,),
        )
        return True
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
    from backend.app.services.long_lived_tokens import STREAM_SCOPES, verify_token

    async with _auth_database_errors(), async_session() as db:
        record = await verify_token(db, token, scope=STREAM_SCOPES)
        if record is not None and printer_id is not None:
            # N62 (r1 B01): a long-lived token shows its owner's printers, no other.
            from backend.app.core.printer_scope import allows

            if not allows(await _long_lived_owner_scope(db, record), printer_id):
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Printer not found")
        if record is not None and request is not None:
            from backend.app.services.live_authority import LiveDescriptor, monotonic_expiry

            request.state.live_descriptor = LiveDescriptor(
                record._auth_capture,
                (Permission.CAMERA_VIEW.value,),
                expires=monotonic_expiry(record.expires_at),
                long_lived_scope=record.scope,
            )
        return record is not None


# --- Media tokens (audit D9 a2, upstream 816f073a) ---
# ``<img src>`` / ``<video src>`` cannot carry an Authorization header, so the
# pictures and videos of the app need a credential that fits in a URL. Two
# answers stood before this one, both wrong: most media routes were ANONYMOUS
# (any thumbnail, plate, QR code or timelapse to anyone who could reach the
# install and guess an id), and the rest borrowed the CAMERA stream token —
# which costs ``camera:view`` and names nobody, so a library-only user saw broken
# images and no route could tell one user's rows from another's.
#
# A media token is minted by any signed-in user (``POST /auth/media-token``) and
# records WHO — like the websocket token. The routes then apply the permission
# and ownership rules of the resource they serve, through
# ``require_media_permission`` / ``require_media_ownership_permission``, which
# also accept the ordinary headers. Deliberately narrower than the camera token:
# no long-lived scope passes here — camera / wall / overlay tokens live in kiosks
# and Home Assistant to show VIDEO, and are anonymous by construction.
MEDIA_TOKEN_EXPIRE_MINUTES = 60
_MEDIA_TOKEN_REQUIRED = "Valid media token required. Obtain one from POST /api/v1/auth/media-token"


async def create_media_token(*, authority: FrozenAuthority):
    if authority.kind != "session":
        raise refused()
    return await _mint_ephemeral(authority, TokenType.MEDIA, timedelta(minutes=MEDIA_TOKEN_EXPIRE_MINUTES))


async def _media_token_authority(token):
    principal = await resolve_ephemeral_authority(token, TokenType.MEDIA)
    if principal.capture.kind != "session":
        raise refused()
    return JWTAuthority(
        principal.user,
        frozenset(principal.user.get_permissions()),
        principal.user.is_admin,
        principal.capture,
        principal.auth_source,
    )


# --- Download grants (G10 D, spec r4 §8.2) ---
# A browser saves a prepared download natively — a navigation, which cannot
# carry an Authorization header and must not pass through a JavaScript Blob. So
# the page asks for a GRANT: one use, two minutes to START the download, bound
# to one job of one runtime generation and to the session that asked.
#
# Unlike the other ephemeral tokens this one is stored as its SHA-256: the
# secret travels in a URL (history, a proxy log), and a database copy must not
# be enough to redeem it. It is therefore looked up by hash and never through
# ``resolve_ephemeral_authority``. Redeeming deletes the row atomically; what
# authorises the bytes afterwards is the captured parent session, re-read on the
# live-authority lease while the download runs — not the spent secret.
#
# Browser sessions only (owner, GP2/OD-5): an API key reads the same artifact
# through its own header-authenticated door and is refused here.
MEDIA_DOWNLOAD_GRANT_SECONDS = 120


def _grant_digest(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def create_media_download_grant(
    *, authority: FrozenAuthority, bound_to: str, required_permissions=(), printer_id=None
) -> str:
    if authority.kind != "session":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "A download link is issued to a browser session only")
    async with _auth_database_errors(), async_session() as db:
        proof = await guard_accounts(db, [authority])
        principal = await validate_captured(
            db, authority, required_permissions=required_permissions, printer_id=printer_id, proof=proof
        )
        raw = secrets.token_urlsafe(32)
        now = utcnow()
        db.add(
            AuthEphemeralToken(
                token=_grant_digest(raw),
                token_type=TokenType.MEDIA_DOWNLOAD,
                username=principal.user.username,
                nonce=bound_to,
                created_at=now,
                expires_at=now + timedelta(seconds=MEDIA_DOWNLOAD_GRANT_SECONDS),
                **binding(principal.capture),
            )
        )
        await db.commit()
        return raw


async def redeem_media_download_grant(raw: str, requirements):
    """Spend one grant. Returns ``(JWTAuthority, bound_to)`` or raises 401.

    ``requirements(bound_to, capture)`` is asked BEFORE the grant is spent: it
    returns ``(required_permissions, printer_id)`` for what the grant opens, or
    raises — a grant for a job that is gone is refused without being consumed
    by anything but its own expiry. The delete is the redemption: of two
    requests with one grant, one gets the row.
    """
    digest = _grant_digest(raw or "")
    async with _auth_database_errors(), async_session() as db:
        auth_runtime.track_transaction(db)
        row = (
            await db.execute(
                select(AuthEphemeralToken).where(
                    AuthEphemeralToken.token == digest,
                    AuthEphemeralToken.token_type == TokenType.MEDIA_DOWNLOAD,
                    AuthEphemeralToken.expires_at > utcnow(),
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise refused()
        capture = capture_ephemeral(row)
        if capture.kind != "session":
            raise refused()
        row_id, bound_to = row.id, row.nonce
        required_permissions, printer_id = requirements(bound_to, capture)
        proof = await guard_accounts(db, [capture])
        principal = await validate_captured(
            db, capture, required_permissions=required_permissions, printer_id=printer_id, proof=proof
        )
        check_side(principal)
        result = await db.execute(
            delete(AuthEphemeralToken)
            .where(
                AuthEphemeralToken.id == row_id,
                AuthEphemeralToken.token == digest,
                AuthEphemeralToken.token_type == TokenType.MEDIA_DOWNLOAD,
                AuthEphemeralToken.expires_at > utcnow(),
                AuthEphemeralToken.nonce == bound_to,
                *binding_conditions(capture),
            )
            .returning(AuthEphemeralToken.id)
        )
        if result.scalar_one_or_none() is None:
            raise refused()
        await db.commit()
        authority = JWTAuthority(
            principal.user,
            frozenset(principal.user.get_permissions()),
            principal.user.is_admin,
            principal.capture,
            principal.auth_source,
        )
        return authority, bound_to


def require_media_download_grant(requirements, failure=HTTPException):
    """Route dependency of the native download door: spends the grant in the path, or refuses.

    ``failure`` is the exception class a refusal is raised as — the door answers
    a browser that is saving a file, and words its refusals for that. Returns
    what the grant was bound to; the parent session it captured becomes the
    request's live authority, so the body is sent under the session, not under
    the spent secret.
    """

    async def grant_checker(request: Request, grant: str):
        try:
            authority, bound_to = await redeem_media_download_grant(grant, requirements)
        except HTTPException as exc:
            raise failure(exc.status_code, exc.detail, exc.headers) from None
        remember_live_authority(request, authority)
        return bound_to

    return grant_checker


async def purge_media_download_grants() -> None:
    """Startup: no job survives a restart, so no grant does."""
    async with async_session() as db:
        await db.execute(delete(AuthEphemeralToken).where(AuthEphemeralToken.token_type == TokenType.MEDIA_DOWNLOAD))
        await db.commit()


# --- WebSocket connection tokens ---
# Short-lived, reusable tokens gating ``/api/v1/ws``. The Starlette
# ``@app.middleware("http")`` auth gate only sees the "http" scope, so it never
# intercepts the WebSocket upgrade — the endpoint was previously open to any
# client that could reach the HTTP port, fanning every printer/archive/inventory
# broadcast out to it (upstream Bambuddy GHSA-r2qv follow-up). Browsers can't set
# Authorization headers on a WebSocket, so the SPA mints a token via
# ``POST /auth/ws-token`` (behind ``Permission.WEBSOCKET_CONNECT``) and passes it
# as ``?token=`` — the same pattern as camera-stream tokens.
WEBSOCKET_TOKEN_EXPIRE_MINUTES = 60


async def create_websocket_token(*, authority: FrozenAuthority):
    return await _mint_ephemeral(
        authority,
        TokenType.WEBSOCKET,
        timedelta(minutes=WEBSOCKET_TOKEN_EXPIRE_MINUTES),
        required_permissions=(Permission.WEBSOCKET_CONNECT.value,),
    )


async def verify_websocket_token(token):
    return await authenticate_websocket_authority(token) is not None


async def authenticate_websocket_token(token):
    resolved = await authenticate_websocket_authority(token)
    return (True, resolved[1]) if resolved is not None else (False, None)


async def resolve_websocket_token_user(token):
    resolved = await authenticate_websocket_authority(token)
    return resolved[1] if resolved is not None else None


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against a hash.

    Uses pbkdf2_sha256 which handles long passwords automatically.
    """
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    """Hash a password.

    Uses pbkdf2_sha256 which is secure and has no password length limit.
    """
    return pwd_context.hash(password)


def create_access_token(data: dict, expires_delta: timedelta | None = None) -> str:
    """Create a JWT access token with ``jti`` (revocation) and ``iat`` (freshness) claims."""
    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    jti = secrets.token_hex(16)
    to_encode.update({"exp": expire, "jti": jti, "iat": now})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


# ---------------------------------------------------------------------------
# Refresh tokens (§18.14 sliding session)
# ---------------------------------------------------------------------------


def _hash_refresh_token(raw: str) -> str:
    """SHA-256 hex of the raw cookie value.

    Raw refresh tokens never touch the DB — only their hash. Stolen DB → rows
    can't be replayed against /auth/refresh because the raw value was only
    ever in the client's cookie. Uses hashlib (stdlib) intentionally — the
    existing MFA module uses the same primitive for TOTP shared-secret
    fingerprints, so dev dependencies stay flat.
    """
    import hashlib

    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# Public name for the same primitive. Anything we hand a client and must later
# recognise — a refresh cookie, a password-reset link — is stored as this hash
# and never in the clear, so a stolen database yields nothing replayable.
hash_client_secret = _hash_refresh_token


def refresh_token_ttl(remember_me: bool, ceiling_hours: int = SESSION_MAX_HOURS_HARD_CEILING) -> timedelta:
    """Absolute DB-side TTL for a refresh token.

    Without ``remember_me`` the cookie is a session cookie (closes with the
    browser), but a session-cookie alone doesn't stop a server-side replay
    if the user just locks the screen and leaves the tab open — hence the
    separate 12 h DB-cap that kicks in even if the browser stays open.

    ``ceiling_hours`` clamps the resulting TTL to the admin-configured session
    ceiling (#1706). Defaults to the hard ceiling so callers that don't pass it
    keep the pre-#1706 behaviour.
    """
    base = (
        timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS_REMEMBER)
        if remember_me
        else timedelta(hours=REFRESH_TOKEN_EXPIRE_HOURS_SESSION)
    )
    return min(base, timedelta(hours=ceiling_hours))


async def create_refresh_token(db, *, authority: FrozenAuthority, remember_me: bool, ceiling_hours=None):
    principal = await validate_captured(db, authority)
    issued = await stage_session(
        db,
        VerifiedOutcome(capture_account(principal.user), principal.auth_source),
        remember_me=remember_me,
        remote=principal.remote,
        existing_sid=authority.sid,
    )
    return issued.raw_refresh, issued.sid, issued.expires_at


def _within_reuse_grace(used_at: datetime, now: datetime) -> bool:
    """True when ``used_at`` is recent enough to be a self-race, not a replay.

    Naive timestamps are read as UTC: the column is written from
    ``datetime.now(timezone.utc)`` but SQLite hands it back without a tzinfo,
    and comparing naive to aware raises. Getting this wrong would not fail
    loudly — it would throw inside the refresh path and log everyone out, which
    is the very symptom being fixed.
    """
    if used_at.tzinfo is None:
        used_at = used_at.replace(tzinfo=timezone.utc)
    return (now - used_at).total_seconds() <= REFRESH_REUSE_GRACE_SECONDS


async def verify_and_consume_refresh_token(db, raw_token: str):
    from sqlalchemy import update

    token_hash = _hash_refresh_token(raw_token)
    row = (
        await db.execute(
            select(AuthEphemeralToken).where(
                AuthEphemeralToken.token == token_hash, AuthEphemeralToken.token_type == TokenType.REFRESH
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None, None, "invalid"
    try:
        capture = capture_ephemeral(row)
        proof = await guard_accounts(db, [capture])
        check_side(await validate_captured(db, capture, proof=proof))
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
        return None, None, "invalid"
    # Refresh rows are locked after their account/session lifetime guard.
    row = (
        await db.execute(
            select(AuthEphemeralToken)
            .where(AuthEphemeralToken.token == token_hash, AuthEphemeralToken.token_type == TokenType.REFRESH)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    now = utcnow()
    if row is None or row.family_id != capture.sid or utc_naive(row.expires_at) <= now:
        return None, None, "invalid"
    if row.used_at is not None:
        if _within_reuse_grace(row.used_at, now.replace(tzinfo=timezone.utc)):
            return row.username, row.family_id, "race"
        await revoke_refresh_family(db, row.family_id)
        return row.username, row.family_id, "reuse"
    result = await db.execute(
        update(AuthEphemeralToken)
        .where(AuthEphemeralToken.id == row.id, AuthEphemeralToken.used_at.is_(None))
        .values(used_at=now)
    )
    return row.username, row.family_id, "ok" if result.rowcount else "race"


async def revoke_refresh_family(db, family_id: str):
    session = await db.get(AuthSession, family_id)
    if session is not None:
        from backend.app.core.auth_lifetime import stage_revoke_session

        await stage_revoke_session(
            db,
            FrozenAuthority("session", session.account_identity, session.user_id, session.generation, session.sid),
            "refresh_revoked",
        )
    else:
        await db.execute(delete(AuthEphemeralToken).where(AuthEphemeralToken.family_id == family_id))


def refresh_cookie_secure_flag(request) -> bool:
    """Resolve the ``Secure`` flag for the refresh-token cookie.

    Auto-detect by default so the same binary runs seamlessly on plain-HTTP
    LAN installs and HTTPS prod deployments. The operator can force either
    polarity via ``AUTH_REFRESH_COOKIE_SECURE`` (hard override).

    Auto rules:

    - ``request.url.scheme == 'https'`` → Secure=True.
    - When behind a reverse proxy listed in ``TRUSTED_PROXY_IPS`` (existing
      §18.5 env var), honour ``X-Forwarded-Proto`` so Caddy / nginx /
      Traefik terminating TLS upstream of BamDude still produces Secure
      cookies.
    - Anything else → Secure=False. The cookie still gets set on plain
      HTTP, but browsers won't upgrade it to HTTPS-only; acceptable for
      LAN deployments where HTTPS isn't on the table.
    """
    from backend.app.core.config import settings

    if settings.auth_refresh_cookie_secure is not None:
        return settings.auth_refresh_cookie_secure

    scheme = request.url.scheme
    client_host = request.client.host if request.client else None
    if client_host:
        trusted = frozenset(ip.strip() for ip in os.environ.get("TRUSTED_PROXY_IPS", "").split(",") if ip.strip())
        if client_host in trusted:
            xfp = request.headers.get("X-Forwarded-Proto", "").lower()
            if xfp:
                scheme = xfp.split(",")[0].strip()
    return scheme == "https"


async def revoke_all_refresh_tokens_for_user(db, username: str):
    # Compatibility mutation adapter only. Never used to authenticate a token.
    from backend.app.core.auth_lifetime import stage_end_sessions

    user = await get_user_by_username(db, username)
    if user is not None:
        await stage_end_sessions(db, capture_account(user), "credential_changed")


def _is_token_fresh(iat: int | float | None, user: User) -> bool:
    """Return False if the token was issued before the user's last password change.

    Used to invalidate all sessions after a password reset/change (§18.4 M-R7-B / I2).
    Tokens without an ``iat`` claim are rejected unconditionally — every token
    issued by this server carries ``iat`` since §18.4 landed, and any pre-§18.4
    token whose max TTL (24 h) has since expired would already be rejected by
    the ``exp`` check. Legacy tokens without ``iat`` but still valid by ``exp``
    would be the only loss here, and that window closes automatically as they
    time out.
    """
    if iat is None:
        return False
    if not hasattr(user, "password_changed_at") or user.password_changed_at is None:
        # No password change recorded — treat as "no freshness floor", pre-m012 rows.
        return True
    token_issued_at = datetime.fromtimestamp(iat, tz=timezone.utc)
    pca = user.password_changed_at
    if pca.tzinfo is None:
        pca = pca.replace(tzinfo=timezone.utc)
    # JWT iat is whole seconds; truncate pca so tokens issued in the same second pass.
    pca = pca.replace(microsecond=0)
    return token_issued_at >= pca


async def revoke_jti(jti: str, expires_at: datetime, username: str | None = None) -> None:
    """Store a revoked JWT ``jti`` so it is rejected on future requests.

    Silently ignores duplicate inserts (e.g. double-logout replaying the same token).
    """
    async with async_session() as db:
        revoked = AuthEphemeralToken(
            token=jti,
            token_type=TokenType.REVOKED_JTI,
            username=username,
            expires_at=expires_at,
        )
        db.add(revoked)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()  # jti already revoked — desired state, ignore


async def is_jti_revoked(jti: str, db: AsyncSession | None = None) -> bool:
    """Return True if the given ``jti`` has been revoked.

    Pass ``db`` to reuse the caller's session instead of opening a new one
    (issue #2572): callers that already hold a session (e.g. ``/auth/me``)
    otherwise checked out a second pooled connection per request, doubling pool
    pressure — a login burst then exhausted the pool. With ``db`` omitted a
    short session is opened as before, for callers that check the jti before
    they have a session open.
    """

    async def _query(session: AsyncSession) -> bool:
        result = await session.execute(
            select(AuthEphemeralToken).where(
                AuthEphemeralToken.token == jti,
                AuthEphemeralToken.token_type == TokenType.REVOKED_JTI,
            )
        )
        return result.scalar_one_or_none() is not None

    if db is not None:
        return await _query(db)
    async with async_session() as own_db:
        return await _query(own_db)


_collision_warned: set[tuple[str, str]] = set()
"""``(field, folded value)`` pairs already warned about, so the WARNING lands
once per process. The field is part of the key: on an email-as-username install
the same value collides in both columns, and those are two separate renames."""


def _pick_folded_match(rows: list[User], typed: str, field: str) -> User | None:
    """Several rows fold to the same key (a pre-Unicode-fold install may hold
    `Ірина` and `ІРИНА`): the byte-exact match wins, else the oldest account;
    warn once so the administrator renames one. See spec §3.5.

    ``username``/``email`` are UNIQUE under SQLite's BINARY collation and the
    duplicate check in ``routes/users.py`` folded ASCII only until Unicode case
    folding landed, so such a pair can already exist on disk. Returning one of
    them beats ``scalar_one_or_none()``'s ``MultipleResultsFound``, which is a
    500 on login for both accounts.

    This lookup selects a login candidate only. Issued credentials bind the
    immutable account identity and generation, never the folded username.
    """
    if not rows:
        return None
    if len(rows) == 1:
        return rows[0]
    exact = [u for u in rows if getattr(u, field) == typed]
    chosen = exact[0] if exact else min(rows, key=lambda u: u.id)
    key = (field, typed.lower())
    if key not in _collision_warned:
        _collision_warned.add(key)
        if field == "email":
            # Addresses are personal data and a log line travels — into an issue,
            # a paste, a shipped log bundle. The ids are enough to find the rows,
            # and the folded key is the value that was looked up anyway; the
            # spellings the rows hold stay out of it.
            logger.warning(
                "%d user rows fold to the same %s %r (ids %s); using id %d — rename one of them",
                len(rows),
                field,
                key[1],
                ", ".join(str(u.id) for u in rows),
                chosen.id,
            )
        else:
            # Usernames are named: the fix is a rename, and an administrator
            # reading this cannot act on ids alone.
            logger.warning(
                "%d user rows differ only by letter case for %s=%r (%s); using %r — rename one of them",
                len(rows),
                field,
                typed,
                ", ".join(repr(getattr(u, field)) for u in rows),
                getattr(chosen, field),
            )
    return chosen


async def get_user_by_username(db: AsyncSession, username: str) -> User | None:
    """Get a user by username (case-insensitive) with groups loaded for permission checks.

    Several rows can fold to one username — ``_pick_folded_match`` decides which.
    """
    result = await db.execute(
        select(User).where(func.lower(User.username) == func.lower(username)).options(selectinload(User.groups))
    )
    return _pick_folded_match(list(result.scalars().all()), username, "username")


async def get_user_by_email(db: AsyncSession, email: str) -> User | None:
    """Get a user by email (case-insensitive) with groups loaded for permission checks.

    Several rows can fold to one address — ``_pick_folded_match`` decides which.
    """
    result = await db.execute(
        select(User).where(func.lower(User.email) == func.lower(email)).options(selectinload(User.groups))
    )
    return _pick_folded_match(list(result.scalars().all()), email, "email")


async def authenticate_user(db, username: str, password: str):
    user = await get_user_by_username(db, username)
    if user is None or not user.is_active or user.auth_source in {"ldap", "oidc"} or not user.password_hash:
        return None
    captured, hashed = capture_account(user), user.password_hash
    db.expunge(user)
    await db.rollback()
    if not await verify_password_async(password, hashed):
        return None
    user._verified_outcome = VerifiedOutcome(captured, "local")
    return user


async def authenticate_user_by_email(db, email: str, password: str):
    user = await get_user_by_email(db, email)
    if user is None or not user.is_active or user.auth_source in {"ldap", "oidc"} or not user.password_hash:
        return None
    captured, hashed = capture_account(user), user.password_hash
    db.expunge(user)
    await db.rollback()
    if not await verify_password_async(password, hashed):
        return None
    user._verified_outcome = VerifiedOutcome(captured, "local")
    return user


async def has_any_admin(db: AsyncSession) -> bool:
    """Check whether at least one active admin user exists.

    An "admin" is any active user who either:
      - has ``role == 'admin'`` (legacy flag), or
      - is a member of the "Administrators" group.

    Used by the bootstrap / setup flow: if ``has_any_admin()`` is ``False``,
    the system is considered "unconfigured" and the setup middleware will
    block every non-whitelisted endpoint until ``/auth/setup`` creates the
    first admin.
    """
    try:
        # Legacy admin role
        legacy_q = select(func.count()).select_from(User).where(User.is_active.is_(True), User.role == "admin")
        legacy_count = (await db.execute(legacy_q)).scalar_one() or 0
        if legacy_count > 0:
            return True

        # Membership in the "Administrators" group
        group_q = (
            select(func.count())
            .select_from(User)
            .join(user_groups, user_groups.c.user_id == User.id)
            .join(Group, Group.id == user_groups.c.group_id)
            .where(User.is_active.is_(True), Group.name == "Administrators")
        )
        group_count = (await db.execute(group_q)).scalar_one() or 0
        return group_count > 0
    except Exception as e:
        # If the query fails (e.g. tables not yet created on fresh install),
        # treat it as "no admin" so the setup flow is reachable.
        logger.debug("has_any_admin() query failed: %s", e)
        return False


class APIKeyValidationFailure(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class APIKeyAuthority:
    key: APIKey
    owner: User | None
    owner_required: bool
    scope_flags: frozenset[str]
    owner_permissions: frozenset[str]
    owner_is_admin: bool
    energy_cost_allowed: bool
    mcp_allowed: bool = False
    notifications_send_allowed: bool = False
    mcp_logs_allowed: bool = False
    mcp_personal_allowed: bool = False
    mcp_camera_allowed: bool = False
    capture: FrozenAuthority | None = None


def _match_api_key(credential: str, candidates: list[tuple[int, str]]) -> tuple[int, str] | None:
    for key_id, key_hash in candidates:
        if verify_password(credential, key_hash):
            return key_id, key_hash
    return None


async def _scan_api_key(credential: str, candidates: list[tuple[int, str]]) -> tuple[int, str] | None:
    admission, workers = _key_gates()
    # An overload must not build an unbounded queue of executor futures.
    if admission.locked():
        raise APIKeyValidationFailure("overloaded")
    await admission.acquire()
    try:
        try:
            await asyncio.wait_for(workers.acquire(), timeout=2)
        except TimeoutError as exc:
            raise APIKeyValidationFailure("overloaded") from exc
        try:
            # resolve_api_key_authority shields its owner task. A disconnected
            # client cannot release this slot while the physical thread runs.
            return await asyncio.to_thread(_match_api_key, credential, candidates)
        finally:
            workers.release()
    finally:
        admission.release()


async def _validate_api_key_authority(credential: str) -> APIKeyAuthority:
    if arrived_remote():
        raise APIKeyValidationFailure("invalid")  # a key is for programs on the farm's own network
    async with async_session() as db:
        auth_runtime.track_transaction(db)
        rows = (
            await db.execute(
                select(
                    APIKey.id, APIKey.key_hash, APIKey.connector_identity, APIKey.owner_identity, APIKey.user_id
                ).where(
                    APIKey.enabled.is_(True),
                    APIKey.contract_version == 1,
                    APIKey.retired_at.is_(None),
                    APIKey.retired_reason.is_(None),
                )
            )
        ).all()
    winner = await _scan_api_key(credential, [(r.id, r.key_hash) for r in rows])
    if winner is None:
        raise APIKeyValidationFailure("invalid")
    key_id, key_hash = winner
    original = next(r for r in rows if r.id == key_id and r.key_hash == key_hash)
    capture = FrozenAuthority(
        "key", original.owner_identity or "", original.user_id or 0, key_identity=original.connector_identity
    )
    # Audit owns a separate transaction. Its failure/rollback must never leave
    # a previously read grant as the answer; re-read every authority field last.
    await _read_key_authority(capture, key_hash)
    await _audit_key_use(capture, key_hash)
    return await _read_key_authority(capture, key_hash)


async def _read_key_authority(capture, key_hash):
    async with async_session() as db:
        auth_runtime.track_transaction(db)
        try:
            principal = await validate_captured(db, capture)
        except HTTPException as exc:
            if exc.status_code != 401:
                raise
            raise APIKeyValidationFailure("invalid") from exc
        key, owner = principal.api_key, principal.user
        if key.key_hash != key_hash:
            raise APIKeyValidationFailure("invalid")
        authority = APIKeyAuthority(
            key=key,
            owner=owner,
            owner_required=True,
            scope_flags=frozenset(
                scope for scope in set(_APIKEY_SCOPE_BY_PERMISSION.values()) if getattr(key, scope, False)
            ),
            owner_permissions=frozenset(owner.get_permissions()),
            owner_is_admin=owner.is_admin,
            energy_cost_allowed=bool(key.can_update_energy_cost),
            notifications_send_allowed=bool(key.can_send_notifications),
            mcp_allowed=bool(key.can_access_mcp),
            mcp_logs_allowed=bool(key.can_read_mcp_logs),
            mcp_personal_allowed=bool(key.can_read_mcp_personal),
            mcp_camera_allowed=bool(key.can_read_mcp_camera),
            capture=principal.capture,
        )
    return authority


async def resolve_api_key_authority(request: Request | None, credential: str) -> APIKeyAuthority:
    cache = None if request is None else getattr(request.state, "_api_key_authority_tasks", None)
    if request is not None and cache is None:
        cache = {}
        request.state._api_key_authority_tasks = cache
    task = None if cache is None else cache.get(credential)
    if task is None:
        task = auth_runtime.spawn(_validate_api_key_authority(credential))
        _api_key_tasks.add(task)

        def done(completed: asyncio.Task) -> None:
            _api_key_tasks.discard(completed)
            if not completed.cancelled():
                completed.exception()  # consume if the requester disconnected

        task.add_done_callback(done)
        if cache is not None:
            cache[credential] = task
    try:
        return await asyncio.shield(task)
    except AUTH_DATABASE_FAILURES as exc:
        raise HTTPException(
            status_code=503, detail="Authentication temporarily unavailable", headers={"Retry-After": "5"}
        ) from exc


async def _validate_api_key(db: AsyncSession, api_key_value: str, request: Request | None = None) -> APIKey | None:
    """Compatibility adapter; validation owns its own short transactions."""
    try:
        return (await resolve_api_key_authority(request, api_key_value)).key
    except APIKeyValidationFailure as exc:
        if exc.reason == "overloaded":
            raise HTTPException(status_code=503, detail="API key validation is busy") from exc
        return None


async def _api_key_authority_or_none(request: Request | None, credential: str) -> APIKeyAuthority | None:
    try:
        return await resolve_api_key_authority(request, credential)
    except APIKeyValidationFailure as exc:
        if exc.reason == "overloaded":
            raise HTTPException(status_code=503, detail="API key validation is busy") from exc
        return None


class JWTValidationFailure(Exception):
    """A credential failure; adapters retain their existing HTTP vocabulary."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class JWTAuthority:
    """Request-local, fully checked authority plus a detached compatibility user."""

    user: User
    permissions: frozenset[str]
    is_admin: bool
    capture: FrozenAuthority | None = None
    auth_source: str | None = None

    def has_all(self, *permissions: str) -> bool:
        return self.is_admin or all(permission in self.permissions for permission in permissions)

    def has_any(self, *permissions: str) -> bool:
        return self.is_admin or any(permission in self.permissions for permission in permissions)


async def _validate_jwt_authority(token: str) -> JWTAuthority:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise JWTValidationFailure("expired") from exc
    except JWTError as exc:
        raise JWTValidationFailure("invalid") from exc
    uid, generation, sid = payload.get("uid"), payload.get("gen"), payload.get("sid")
    if (
        not isinstance(uid, str)
        or not uid
        or not isinstance(generation, int)
        or isinstance(generation, bool)
        or not isinstance(sid, str)
        or not sid
    ):
        raise JWTValidationFailure("invalid")
    capture = FrozenAuthority("session", uid, 0, generation, sid)
    async with async_session() as db:
        auth_runtime.track_transaction(db)
        if payload.get("jti") and await is_jti_revoked(payload["jti"], db):
            raise JWTValidationFailure("revoked")
        try:
            principal = await validate_captured(db, capture)
            check_side(principal)
        except HTTPException as exc:
            if exc.status_code != 401:
                raise
            raise JWTValidationFailure("revoked") from exc
        principal.user._auth_capture = principal.capture
        principal.user._auth_source = principal.auth_source
        principal.user._auth_expires = datetime.fromtimestamp(payload["exp"], timezone.utc).replace(tzinfo=None)
        principal.user._auth_jti = payload.get("jti")
        return JWTAuthority(
            principal.user,
            frozenset(principal.user.get_permissions()),
            principal.user.is_admin,
            principal.capture,
            principal.auth_source,
        )


async def resolve_jwt_authority(request: Request | None, token: str) -> JWTAuthority:
    """Validate once per credential per request, never across requests."""
    if request is None:
        try:
            return await _validate_jwt_authority(token)
        except AUTH_DATABASE_FAILURES as exc:
            raise HTTPException(
                status_code=503, detail="Authentication temporarily unavailable", headers={"Retry-After": "5"}
            ) from exc
    cache = getattr(request.state, "_jwt_authority_tasks", None)
    if cache is None:
        cache = {}
        request.state._jwt_authority_tasks = cache
    task = cache.get(token)
    if task is None:
        task = auth_runtime.spawn(_validate_jwt_authority(token))
        cache[token] = task
    try:
        return await asyncio.shield(task)
    except AUTH_DATABASE_FAILURES as exc:
        raise HTTPException(
            status_code=503, detail="Authentication temporarily unavailable", headers={"Retry-After": "5"}
        ) from exc


async def finish_request_auth(request: Request) -> None:
    """Reap any in-flight auth work when an HTTP request is cancelled."""
    cache = getattr(request.state, "_jwt_authority_tasks", None)
    if cache:
        pending = [task for task in cache.values() if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        cache.clear()
    # A key hash may still be executing after client cancellation. Its task is
    # tracked by _api_key_tasks until the thread really finishes; do not cancel
    # it or free a worker slot early.
    key_cache = getattr(request.state, "_api_key_authority_tasks", None)
    if key_cache:
        key_cache.clear()


def _credentials_exception() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user_optional(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
    request: Request = None,
) -> User | None:
    """Get the current authenticated user from JWT token, or None if not authenticated.

    §18.4: also checks ``jti`` (revocation) and ``iat`` (freshness vs
    ``user.password_changed_at``). Tokens that fail either check are treated
    exactly like malformed tokens — return None.
    """
    if selected_api_key(request, credentials) is not None or credentials is None:
        return None

    try:
        authority = await resolve_jwt_authority(request, credentials.credentials)
        remember_live_authority(request, authority)
        return authority.user
    except JWTValidationFailure:
        return None


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
    request: Request = None,
) -> User:
    """Get the current authenticated user from JWT token.

    §18.4: rejects revoked ``jti`` values and tokens issued before the user's
    last password change (``iat < password_changed_at``).
    """
    if selected_api_key(request, credentials) is not None or credentials is None:
        raise _credentials_exception()
    try:
        authority = await resolve_jwt_authority(request, credentials.credentials)
        remember_live_authority(request, authority)
        return authority.user
    except JWTValidationFailure as exc:
        if exc.reason == "inactive":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User account is disabled",
            ) from exc
        raise _credentials_exception() from exc


async def get_current_active_user(current_user: Annotated[User, Depends(get_current_user)]) -> User:
    """Get the current active user (alias for clarity)."""
    return current_user


# New keys carry BamDude's own prefix. ``bb_`` is Bambuddy's, inherited with the
# fork. m223 retired every key issued before it, ``bb_`` ones included, so what is
# left is recognition: such a key is refused as a key, never taken for a session
# token. Validation never reads the prefix (the whole key is verified against each
# hash); it only tells a Bearer key from a session JWT, and ``is_api_key_token`` is
# the one place that asks.
API_KEY_PREFIX = "bd_"
LEGACY_API_KEY_PREFIXES = ("bb_",)
_API_KEY_PREFIXES = (API_KEY_PREFIX, *LEGACY_API_KEY_PREFIXES)


def is_api_key_token(token: str | None) -> bool:
    """True when a Bearer credential is an API key rather than a session JWT."""
    return bool(token) and token.startswith(_API_KEY_PREFIXES)


def remember_live_authority(request, authority, permissions=()):
    """Capture the actual gate winner; never another secret resolution."""
    if request is None or authority.capture is None:
        return
    from backend.app.services.live_authority import LiveDescriptor, monotonic_expiry

    user = authority.owner if isinstance(authority, APIKeyAuthority) else authority.user
    expires = (
        authority.key.expires_at if isinstance(authority, APIKeyAuthority) else getattr(user, "_auth_expires", None)
    )
    previous = getattr(request.state, "live_descriptor", None)
    descriptor = LiveDescriptor(
        authority.capture,
        tuple(permissions),
        expires=monotonic_expiry(expires),
        jti=None if isinstance(authority, APIKeyAuthority) else getattr(user, "_auth_jti", None),
    )
    if previous is not None and previous.capture == descriptor.capture:
        descriptor = replace(
            descriptor,
            permissions=tuple(dict.fromkeys((*previous.permissions, *descriptor.permissions))),
            any_permissions=previous.any_permissions,
            expires=min(previous.expires, descriptor.expires),
        )
    request.state.live_descriptor = descriptor


def live_capture(request):
    """The capture of the credential the request's gate (or a spent grant) admitted; refused without one."""
    descriptor = getattr(request.state, "live_descriptor", None)
    if descriptor is None:
        raise refused()
    return descriptor.capture


def selected_api_key(request=None, credentials=None, x_api_key=None) -> str | None:
    """Presence selects one key attempt, including an explicitly empty header."""
    if request is not None and "x-api-key" in request.headers:
        return request.headers["x-api-key"]
    if x_api_key is not None:
        return x_api_key
    bearer = credentials.credentials if credentials is not None else None
    if bearer is None and request is not None:
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            bearer = value.strip()
    return bearer if is_api_key_token(bearer) else None


def reject_key_on_token_only_door(request):
    """A key attempt cannot fall back to a kiosk or one-use URL credential."""
    if selected_api_key(request) is not None:
        raise refused()


def generate_api_key() -> tuple[str, str, str]:
    """Generate a new API key.

    Returns:
        tuple: (full_key, key_hash, key_prefix)
            - full_key: The complete API key (only shown once on creation)
            - key_hash: Hashed version for storage and verification
            - key_prefix: First 8 characters for display purposes
    """
    # Generate a secure random API key (32 bytes = 64 hex characters)
    full_key = f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"
    key_hash = get_password_hash(full_key)
    key_prefix = full_key[:8] + "..." if len(full_key) > 8 else full_key
    return full_key, key_hash, key_prefix


async def get_api_key(
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    db: AsyncSession = Depends(get_db),
    request: Request = None,
) -> APIKey:
    """Get and validate API key from request headers.

    Checks both 'Authorization: Bearer <key>' and 'X-API-Key: <key>' headers.
    """
    api_key_value = None
    if x_api_key is not None:
        api_key_value = x_api_key
    elif authorization and authorization.startswith("Bearer "):
        api_key_value = authorization.replace("Bearer ", "")

    if not api_key_value:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API key required. Provide 'X-API-Key' header or 'Authorization: Bearer <key>'",
        )

    try:
        return (await resolve_api_key_authority(request, api_key_value)).key
    except APIKeyValidationFailure as exc:
        if exc.reason == "overloaded":
            raise HTTPException(status_code=503, detail="API key validation is busy") from exc
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API key has expired" if exc.reason == "expired" else "Invalid API key",
        ) from exc


# ---------------------------------------------------------------------------
# API-key permission allowlist (upstream Bambuddy GHSA-r2qv-8222-hqg3, v0.2.4.5)
# ---------------------------------------------------------------------------
# Until now, the API-key branches of ``require_permission`` /
# ``require_any_permission`` / ``require_ownership_permission`` returned
# ``None`` (or ``(None, True)``) for ANY valid key, ignoring its scope flags.
# A key with every checkbox unticked could still start/stop prints, reorder
# the queue, reprint archives, delete any user's library files, and read every
# endpoint — the scope flags were only ever enforced by ``check_permission()``
# inside the legacy webhook router.
#
# Fix: ``_check_apikey_permissions`` now requires every requested Permission to
# be present in ``_APIKEY_SCOPE_BY_PERMISSION`` (allowlist) AND its scope flag
# to be True on the key. Unmapped permissions = administrative = 403. A new
# Permission added to ``core/permissions.py`` without an allowlist/denylist
# entry is therefore denied for API keys by default (fail-closed-by-construction),
# and the drift-detection test forces a conscious classification for each.
#
# Mapping (see also the api-keys docs):
#   can_read_status     → every ``*_READ`` + camera + stats + system + websocket
#   can_queue           → queue write ops + archive reprint
#   can_control_printer → physical printer + smart-plug control
#   can_manage_library  → library upload/rename/delete-OWN + notes + MakerWorld import
#   can_manage_inventory→ inventory + forecast writes (+ SpoolBuddy-kiosk writes)
#   can_manage_maintenance→ per-printer maintenance log/reset + type-catalog CRUD (#1832 follow-up)
#   can_manage_archives → archive create/update/delete (NOT purge) (#1888)
#   can_manage_projects → project create/update/delete + membership (add-archives) (#1893)
#   can_access_cloud    → cloud auth (defence-in-depth alongside the router gate)
#   admin-only          → unmapped (default-deny): all create/update/delete of
#                         admin resources, settings writes, user/group/api-key
#                         admin, git backup, firmware OTA, discovery scan,
#                         library ALL-ownership + purges
_APIKEY_SCOPE_BY_PERMISSION: dict[Permission, str] = {
    # can_read_status — read-only access to status, history, and configuration
    Permission.PRINTERS_READ: "can_read_status",
    # Legacy flat read flags retained for back-compat with existing API keys;
    # new endpoints gate on the OWN/ALL split (maziggy/bambuddy-security #2).
    # OWN and ALL map to the same read scope — keys have no per-row ownership
    # identity, so a passing key keeps full (can_modify_all=True) read access.
    Permission.ARCHIVES_READ: "can_read_status",
    Permission.ARCHIVES_READ_OWN: "can_read_status",
    Permission.ARCHIVES_READ_ALL: "can_read_status",
    Permission.QUEUE_READ: "can_read_status",
    Permission.QUEUE_READ_OWN: "can_read_status",
    Permission.QUEUE_READ_ALL: "can_read_status",
    Permission.LIBRARY_READ: "can_read_status",
    Permission.LIBRARY_READ_OWN: "can_read_status",
    Permission.LIBRARY_READ_ALL: "can_read_status",
    Permission.ORDERS_READ: "can_read_status",
    Permission.PRODUCTS_READ: "can_read_status",
    Permission.STOCK_READ: "can_read_status",
    Permission.INVENTORY_READ: "can_read_status",
    Permission.INVENTORY_VIEW_ASSIGNMENTS: "can_read_status",
    Permission.INVENTORY_FORECAST_READ: "can_read_status",
    Permission.SMART_PLUGS_READ: "can_read_status",
    # A sensor reading is status, exactly as a plug reading is — so it rides
    # the scope a key already has rather than growing a column of its own.
    Permission.LABEL_TEMPLATES_READ: "can_read_status",
    Permission.LABEL_DEVICES_READ: "can_read_status",
    # ⚠️ The bridge's own two, on a column of their own. POLL mutates — it
    # claims a job — so it is not a read, and a key that can print labels must
    # not thereby reach anything else.
    Permission.LABEL_DEVICES_POLL: "can_print_labels",
    Permission.LABEL_JOBS_CREATE: "can_print_labels",
    Permission.SMART_SENSORS_READ: "can_read_status",
    Permission.CAMERA_VIEW: "can_read_status",
    Permission.MAINTENANCE_READ: "can_read_status",
    Permission.SPARE_PARTS_READ: "can_read_status",
    Permission.PIPELINES_READ: "can_read_status",
    Permission.KPROFILES_READ: "can_read_status",
    Permission.NOTIFICATIONS_READ: "can_read_status",
    Permission.NOTIFICATION_TEMPLATES_READ: "can_read_status",
    Permission.EXTERNAL_LINKS_READ: "can_read_status",
    Permission.FIRMWARE_READ: "can_read_status",
    Permission.AMS_HISTORY_READ: "can_read_status",
    Permission.PRINTER_SENSOR_HISTORY_READ: "can_read_status",
    Permission.STATS_READ: "can_read_status",
    Permission.STATS_FILTER_BY_USER: "can_read_status",
    # ⚠️ USERS_READ_SLIM grants no data an API key could not already reach: for
    # API-keyed requests the permission deps return None as ``current_user``, so
    # the stats/archives user-filter guard short-circuits and ``?created_by_id=N``
    # is already honoured for every N. Without a way to discover the ids, that
    # filter is only addressable by brute force. The slim listing makes it
    # usable; the full USERS_READ listing (emails, roles, group membership,
    # permission sets) stays unmapped = admin-only.
    Permission.USERS_READ_SLIM: "can_read_status",
    Permission.SYSTEM_READ: "can_read_status",
    # SETTINGS_READ stays read-only so kiosk / integration keys can fetch the
    # UI-language setting; SETTINGS_UPDATE remains admin-only (denylist).
    Permission.SETTINGS_READ: "can_read_status",
    Permission.MAKERWORLD_VIEW: "can_read_status",
    Permission.MANYFOLD_VIEW: "can_read_status",
    Permission.WEBSOCKET_CONNECT: "can_read_status",
    # can_queue — queue write ops + reprint (which enqueues an existing archive)
    Permission.QUEUE_CREATE: "can_queue",
    Permission.QUEUE_UPDATE_OWN: "can_queue",
    Permission.QUEUE_UPDATE_ALL: "can_queue",
    Permission.QUEUE_DELETE_OWN: "can_queue",
    Permission.QUEUE_DELETE_ALL: "can_queue",
    Permission.QUEUE_REORDER: "can_queue",
    Permission.ARCHIVES_REPRINT_OWN: "can_queue",
    Permission.ARCHIVES_REPRINT_ALL: "can_queue",
    # can_control_printer — physical-world side effects on hardware
    Permission.PRINTERS_CONTROL: "can_control_printer",
    Permission.FARM_RESUME: "can_control_printer",
    Permission.PRINTERS_FILES: "can_control_printer",
    Permission.PRINTERS_AMS_RFID: "can_control_printer",
    Permission.PRINTERS_CLEAR_PLATE: "can_control_printer",
    Permission.SMART_PLUGS_CONTROL: "can_control_printer",
    # The printer's own options and its K table, so a slicer's printer agent (OrcaBamDude) can do what the
    # slicer's Device tab does (owner, 2026-12-06). A K write goes through the printer, as it does for a person.
    Permission.PRINTERS_OPTIONS: "can_control_printer",
    Permission.KPROFILES_CREATE: "can_control_printer",
    Permission.KPROFILES_UPDATE: "can_control_printer",
    Permission.KPROFILES_DELETE: "can_control_printer",
    # can_manage_library — file-manager scope (upload/rename/delete library
    # entries + notes + MakerWorld import). OWN and ALL ownership variants map to
    # the same scope so the ``require_ownership_permission`` checker (which gates
    # API keys on ``all_perm``) passes a Manage-Library key through — API keys
    # have no per-row ownership identity, so splitting OWN/ALL across
    # allowlist/denylist made the whole library curation surface unreachable via
    # API key (upstream Bambuddy #1832). Matches the ``can_queue`` precedent.
    # LIBRARY_PURGE stays admin-only (bypasses the soft-delete window).
    Permission.LIBRARY_UPLOAD: "can_manage_library",
    Permission.LIBRARY_UPDATE_OWN: "can_manage_library",
    Permission.LIBRARY_UPDATE_ALL: "can_manage_library",
    Permission.LIBRARY_DELETE_OWN: "can_manage_library",
    Permission.LIBRARY_DELETE_ALL: "can_manage_library",
    Permission.LIBRARY_NOTES_WRITE: "can_manage_library",
    Permission.MAKERWORLD_IMPORT: "can_manage_library",
    Permission.MANYFOLD_IMPORT: "can_manage_library",
    # can_manage_inventory — inventory write scope (spool/catalog/forecast +
    # SpoolBuddy-kiosk NFC/scale writes that ride INVENTORY_UPDATE).
    Permission.INVENTORY_CREATE: "can_manage_inventory",
    Permission.INVENTORY_UPDATE: "can_manage_inventory",
    Permission.INVENTORY_DELETE: "can_manage_inventory",
    Permission.INVENTORY_FORECAST_WRITE: "can_manage_inventory",
    # can_manage_maintenance — carved out of the admin denylist so HA-style
    # automations can log "cleaned nozzle" / reset a maintenance counter via
    # ``POST /maintenance/items/{item_id}/perform`` without granting broader
    # printer control or settings write (upstream Bambuddy #1832 follow-up).
    # Also covers per-printer maintenance CRUD (assign/remove items, edit
    # intervals) and the maintenance-type-catalog CRUD (a config surface —
    # grouping it with item writes matches the operator mental model of "keys
    # that log maintenance can also manage what gets tracked"). MAINTENANCE_READ
    # stays under can_read_status.
    Permission.MAINTENANCE_CREATE: "can_manage_maintenance",
    Permission.MAINTENANCE_UPDATE: "can_manage_maintenance",
    Permission.MAINTENANCE_DELETE: "can_manage_maintenance",
    # The spare-parts catalog rides the maintenance scope: a key that logs maintenance
    # records the parts it used and keeps the catalog it draws from.
    Permission.SPARE_PARTS_UPDATE: "can_manage_maintenance",
    Permission.SPARE_PARTS_MANAGE: "can_manage_maintenance",
    # can_manage_archives — print-history curation. Carved out of the admin
    # denylist so automations can prune old prints via API key (#1888): the
    # archive delete/update routes gate on
    # ``require_ownership_permission(ARCHIVES_*_ALL, ARCHIVES_*_OWN)``, which
    # resolves the ALL permission for API keys (no per-row ownership identity,
    # same as can_manage_library), so OWN and ALL map to the same scope.
    # ARCHIVES_PURGE stays admin-only (denylist) as a genuinely destructive op
    # that drops the print's stats contribution, mirroring LIBRARY_PURGE.
    # ARCHIVES_REPRINT_* stays under can_queue (it enqueues a print).
    Permission.ARCHIVES_CREATE: "can_manage_archives",
    Permission.ARCHIVES_UPDATE_OWN: "can_manage_archives",
    Permission.ARCHIVES_UPDATE_ALL: "can_manage_archives",
    Permission.ARCHIVES_DELETE_OWN: "can_manage_archives",
    Permission.ARCHIVES_DELETE_ALL: "can_manage_archives",
    # can_manage_projects — the Workshop's writes (orders, catalog, customers, stock,
    # filing prints). Carved out of the admin denylist so automations can create orders
    # and batch-add archives via API key (#1893). The Workshop's rights have no OWN/ALL
    # split, so every write maps directly to the one scope (WS-13 E13, m194); the reads
    # stay under can_read_status.
    Permission.ORDERS_CREATE: "can_manage_projects",
    Permission.ORDERS_UPDATE: "can_manage_projects",
    Permission.ORDERS_DELETE: "can_manage_projects",
    Permission.ORDERS_FILE_PRINTS: "can_manage_projects",
    Permission.PRODUCTS_CREATE: "can_manage_projects",
    Permission.PRODUCTS_UPDATE: "can_manage_projects",
    Permission.PRODUCTS_DELETE: "can_manage_projects",
    # A customer's contacts are personal data: not the status scope's (WS-13 E13 O14).
    Permission.CUSTOMERS_READ: "can_manage_projects",
    Permission.CUSTOMERS_CREATE: "can_manage_projects",
    Permission.CUSTOMERS_UPDATE: "can_manage_projects",
    Permission.CUSTOMERS_DELETE: "can_manage_projects",
    # Not can_manage_inventory: m086 set that scope equal to can_queue on old keys, which
    # would hand finished-goods writes to keys whose Workshop scope m104 switched off.
    Permission.STOCK_MOVE: "can_manage_projects",
    Permission.STOCK_ADJUST: "can_manage_projects",
    # can_access_cloud — narrow opt-in; also enforced at the router-level
    # ``_cloud_api_key_gate``, gated here too for defence-in-depth.
    Permission.CLOUD_AUTH: "can_access_cloud",
    # ORCA_CLOUD_AUTH folds into the same ``can_access_cloud`` scope: same trust
    # dimension (third-party cloud access for profile sync), so an operator who
    # already accepted "this key can talk to clouds for the owner" doesn't need
    # a second toggle for Orca. Splitting later requires a new column + migration
    # — easy to add if the trust dimensions diverge.
    Permission.ORCA_CLOUD_AUTH: "can_access_cloud",
    # 3D Filament Profiles (upstream #2981): the same trust dimension again, a
    # third-party account the key may use on its owner's behalf.
    Permission.THREEDFP_AUTH: "can_access_cloud",
}

# Retained for documentation + drift-detection. Entries here are also absent
# from ``_APIKEY_SCOPE_BY_PERMISSION`` so they fail closed via the allowlist;
# this frozenset is a redundant explicit "these are admin" marker, not the
# load-bearing check.
_APIKEY_DENIED_PERMISSIONS: frozenset[Permission] = frozenset(
    {
        # ⚠️ A group permission, never a key one. There is no automation
        # reason to redesign a label, and the consequence of a bad one shows
        # up on every label printed afterwards.
        Permission.LABEL_TEMPLATES_WRITE,
        # ⚠️ Adopting a device decides that a printer on somebody's desk may
        # receive our labels. Pairing is a person's judgement, not a key's.
        Permission.LABEL_DEVICES_MANAGE,
        # A person's own DrukArmy account: they connect it and see it themselves; no automation asks for it.
        Permission.DRUKARMY_AUTH,
        # Settings administration (cred storage; rewriting these reaches SMTP/LDAP/MQTT).
        Permission.SETTINGS_UPDATE,
        # Installing an update of BamDude restarts the farm's server: a person's decision.
        Permission.UPDATES_APPLY,
        Permission.SETTINGS_BACKUP,
        Permission.SETTINGS_RESTORE,
        # User / group / API-key administration.
        Permission.USERS_READ,
        Permission.USERS_CREATE,
        Permission.USERS_UPDATE,
        Permission.USERS_DELETE,
        Permission.GROUPS_READ,
        Permission.GROUPS_CREATE,
        Permission.GROUPS_UPDATE,
        Permission.GROUPS_DELETE,
        Permission.API_KEYS_READ,
        Permission.API_KEYS_CREATE,
        Permission.API_KEYS_UPDATE,
        Permission.API_KEYS_DELETE,
        # Git backup admin + firmware OTA.
        Permission.GIT_BACKUP,
        Permission.GIT_RESTORE,
        Permission.FIRMWARE_UPDATE,
        # Resource administration (CRUD on the catalog/registry itself).
        Permission.PRINTERS_CREATE,
        Permission.PRINTERS_UPDATE,
        Permission.PRINTERS_DELETE,
        # ARCHIVES_CREATE / _UPDATE_OWN / _UPDATE_ALL / _DELETE_OWN / _DELETE_ALL
        # moved to the allowlist under can_manage_archives (#1888) — splitting
        # them across allow/deny made the whole archive-management surface
        # unreachable for API keys via require_ownership_permission (same
        # regression class as the library/maintenance carve-outs). ARCHIVES_PURGE
        # stays denied as a genuinely destructive op that drops the print's
        # stats contribution.
        Permission.ARCHIVES_PURGE,
        # LIBRARY_UPDATE_ALL / LIBRARY_DELETE_ALL moved to the allowlist under
        # can_manage_library (#1832) — splitting them across allow/deny made the
        # library curation surface unreachable for API keys via
        # require_ownership_permission. Purge stays denied (genuinely destructive).
        Permission.LIBRARY_PURGE,
        # The Workshop's writes moved to the allowlist under
        # can_manage_projects (#1893) — they were denied for every API key,
        # making the project-management surface (create, add-archives, delete)
        # unreachable, same regression class as the archives/library carve-outs.
        # MAINTENANCE_CREATE / _UPDATE / _DELETE moved to the allowlist under
        # can_manage_maintenance (#1832 follow-up) for the same reason.
        # Slicer Pipelines writes/runs are admin-only for API keys (no scope column),
        # mirroring upstream's deny; PIPELINES_READ rides can_read_status above.
        Permission.PIPELINES_WRITE,
        # KPROFILES_CREATE / _UPDATE / _DELETE moved to the allowlist under can_control_printer (2026-12-06):
        # the slicer's Device tab saves, picks and deletes K on the printer, as a person does.
        Permission.NOTIFICATIONS_CREATE,
        Permission.NOTIFICATIONS_UPDATE,
        Permission.NOTIFICATIONS_DELETE,
        Permission.NOTIFICATIONS_USER_EMAIL,
        # The inbox belongs to a person: a key has no user to put an item in front of.
        Permission.NOTIFICATIONS_INBOX,
        Permission.NOTIFICATION_TEMPLATES_UPDATE,
        Permission.EXTERNAL_LINKS_CREATE,
        Permission.EXTERNAL_LINKS_UPDATE,
        Permission.EXTERNAL_LINKS_DELETE,
        Permission.SMART_PLUGS_CREATE,
        Permission.SMART_PLUGS_UPDATE,
        Permission.SMART_PLUGS_DELETE,
        Permission.SMART_SENSORS_CREATE,
        Permission.SMART_SENSORS_UPDATE,
        Permission.SMART_SENSORS_DELETE,
        # Network scanning — operator only (no API-key scope for this).
        Permission.DISCOVERY_SCAN,
        # Cloud Link pairing. Deliberately NOT folded into can_access_cloud:
        # that scope says "this key may talk to a cloud on the owner's behalf",
        # which is outbound and revocable at the far end. CLOUD_LINK_MANAGE is
        # the opposite direction — it decides that something outside the LAN may
        # reach in, and mints the instance secret that lets it. A credential
        # that lives in somebody's automation script does not get to make that
        # call, so there is no scope column for it and none should be added.
        Permission.CLOUD_LINK_MANAGE,
    }
)


def _resolve_apikey_scope(perm_string: str) -> str | None:
    """Return the scope-flag attribute name gating ``perm_string`` for API keys.

    None when the permission is unmapped (= admin-only / not API-key-usable).
    """
    try:
        perm = Permission(perm_string)
    except ValueError:
        return None
    return _APIKEY_SCOPE_BY_PERMISSION.get(perm)


def apikey_effective_permissions(api_key: APIKey, owner: User | None = None) -> list[str]:
    """Return the permissions ``api_key`` can actually exercise, sorted.

    This is the exact set ``_check_apikey_permissions`` will let through: every
    mapped permission whose scope flag is True on the key, further narrowed to
    what ``owner`` may do. Unmapped permissions are administrative and never
    resolve for a key, so they are absent.

    ⚠️ ``owner=None`` means a **legacy ownerless key**, where the scope flags
    are the whole of the key's authority — not "skip the owner check". A caller
    holding an owned key must pass the owner, or ``/auth/me`` will over-report
    and drift from the gate, which is the whole defect this pairs with.
    """
    return sorted(
        perm.value
        for perm, scope_attr in _APIKEY_SCOPE_BY_PERMISSION.items()
        if getattr(api_key, scope_attr, False) and (owner is None or owner.has_permission(perm.value))
    )


async def acting_user(request: Request, db: AsyncSession, current_user: User | None) -> User | None:
    """Who a write is recorded against: the signed-in user, or — for an API key,
    whose requests reach a route with ``current_user`` None — the key's owner.
    None only for an ownerless key (or no credential at all): «the system».

    The authority lookup is the one the permission gate already made for this
    request (``resolve_api_key_authority`` caches it per request), so this costs
    the owner's row and nothing else.
    """
    credential = selected_api_key(request)
    if credential is None:
        return current_user
    try:
        authority = await resolve_api_key_authority(request, credential)
    except APIKeyValidationFailure as exc:
        if exc.reason == "overloaded":
            raise HTTPException(503, "API key validation is busy") from exc
        raise refused() from exc
    return await resolve_apikey_owner(db, authority.key)


async def resolve_apikey_owner(db: AsyncSession, api_key: APIKey) -> User:
    async with _auth_database_errors():
        return (await validate_captured(db, capture_key(api_key))).user


async def authorize_api_key(
    db: AsyncSession,
    api_key: APIKey,
    perm_strings: list[str],
    *,
    require_any: bool = False,
    authority: APIKeyAuthority | None = None,
) -> None:
    """Resolve the key's owner and run the full permission gate. Raises 403.

    The single entry point for every route-level gate: resolving the owner and
    then forgetting to use it is exactly the drift this exists to prevent.
    """
    if authority is None:
        owner = await resolve_apikey_owner(db, api_key)
    else:
        owner = authority.owner
        if authority.owner_required and (owner is None or not owner.is_active):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="API key owner is deactivated or no longer exists",
            )
    _check_apikey_permissions(
        api_key,
        perm_strings,
        owner=owner,
        require_any=require_any,
        scope_flags=authority.scope_flags if authority is not None else None,
        owner_permissions=authority.owner_permissions if authority is not None else None,
        owner_is_admin=authority.owner_is_admin if authority is not None else False,
    )


def _check_apikey_permissions(
    api_key: APIKey,
    perm_strings: list[str],
    *,
    owner: User | None = None,
    require_any: bool = False,
    scope_flags: frozenset[str] | None = None,
    owner_permissions: frozenset[str] | None = None,
    owner_is_admin: bool = False,
) -> None:
    """Raise 403 unless ``api_key`` is allowed to use ``perm_strings``.

    Allowlist semantics: every requested permission MUST be present in
    ``_APIKEY_SCOPE_BY_PERMISSION`` AND its scope flag must be True on
    ``api_key``. Unmapped permissions = administrative = 403.

    ⚠️ **A key must not out-rank the user it belongs to**, so when ``owner`` is
    given the permission must additionally be one the owner holds. Scope flags
    are chosen at creation time by whoever holds ``api_keys:create``; that is
    admin-only in the default groups, but a custom group can grant it, and
    without this check such a user could mint themselves a key with
    ``can_control_printer`` and act through it beyond their own permissions.
    ``owner=None`` is only correct for legacy ownerless keys — see
    ``resolve_apikey_owner``.

    By default ALL requested permissions must pass (mirrors
    ``require_permission``). When ``require_any=True``, only one needs to pass
    (mirrors ``require_any_permission``).
    """
    if not perm_strings:
        # Fail closed: an empty perm list would otherwise silently allow.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API keys cannot be used for unspecified permissions",
        )

    last_failure: HTTPException | None = None
    for perm_str in perm_strings:
        scope_attr = _resolve_apikey_scope(perm_str)
        scope_granted = scope_attr is not None and (
            scope_attr in scope_flags if scope_flags is not None else bool(getattr(api_key, scope_attr, False))
        )
        owner_granted = (
            owner_is_admin or perm_str in owner_permissions
            if owner_permissions is not None
            else owner is None or owner.has_permission(perm_str)
        )
        if scope_attr is None:
            failure: HTTPException | None = HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="API keys cannot be used for administrative operations",
            )
        elif not scope_granted:
            failure = HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"API key does not have '{scope_attr}' permission",
            )
        elif owner is not None and not owner_granted:
            failure = HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"API key owner does not have '{perm_str}' permission",
            )
        else:
            failure = None

        if failure is None and require_any:
            return  # at least one passed
        if failure is not None and not require_any:
            raise failure
        last_failure = failure

    if require_any and last_failure is not None:
        raise last_failure


def check_permission(api_key: APIKey, permission: str) -> None:
    """Check if API key has the required permission.

    Args:
        api_key: The API key object
        permission: One of 'queue', 'control_printer', 'read_status'

    Raises:
        HTTPException: If permission is not granted
    """
    permission_map = {
        "queue": "can_queue",
        "control_printer": "can_control_printer",
        "read_status": "can_read_status",
    }

    if permission not in permission_map:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Unknown permission: {permission}",
        )

    attr_name = permission_map[permission]
    if not getattr(api_key, attr_name, False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"API key does not have '{permission}' permission",
        )


# The coarse webhook permission names predate the Permission enum. Each maps to
# the enum member that best represents it, so the owner can be held to the same
# standard here as on the modern routes.
_WEBHOOK_PERMISSION_EQUIVALENT: dict[str, Permission] = {
    "queue": Permission.QUEUE_CREATE,
    "control_printer": Permission.PRINTERS_CONTROL,
    "read_status": Permission.PRINTERS_READ,
}


async def check_webhook_permission(db: AsyncSession, api_key: APIKey, permission: str) -> None:
    """``check_permission`` plus the owner checks the modern routes apply.

    ⚠️ ``/webhook/*`` reaches its scope flags through ``check_permission``
    rather than ``_check_apikey_permissions``, so it does NOT pick up the owner
    narrowing automatically. Without this it would be the way around the gate:
    the same key refused printer control on ``/printers/{id}/stop`` could stop
    the print through ``/webhook/printer/{id}/stop``.

    ``resolve_apikey_owner`` also kills a key whose owner was deactivated,
    which this door would otherwise honour indefinitely.
    """
    check_permission(api_key, permission)
    owner = await resolve_apikey_owner(db, api_key)
    equivalent = _WEBHOOK_PERMISSION_EQUIVALENT.get(permission)
    if owner is not None and equivalent is not None and not owner.has_permission(equivalent.value):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"API key owner does not have '{equivalent.value}' permission",
        )


def check_key_list_access(api_key: APIKey, printer_id: int) -> None:
    """The key's OWN printer list holds ``printer_id`` — or 403. For a synchronous check that has
    no session (``auth_lifetime.validate_loaded``); the owner's narrowing is the live recheck's."""
    from backend.app.core.printer_scope import allows, key_list

    if not allows(key_list(api_key), printer_id):
        raise printer_refusal(printer_id)


async def check_printer_access(db: AsyncSession, api_key: APIKey, printer_id: int) -> None:
    """The key reaches ``printer_id`` — its own list ∩ its owner's scope (N62 D5) — or 403.

    For the doors that take a key outside the permission gates (``/webhook/*``).
    """
    from backend.app.core.printer_scope import allows, key_scope

    owner = await resolve_apikey_owner(db, api_key)
    if not allows(await key_scope(db, api_key, owner), printer_id):
        raise printer_refusal(printer_id)


# Convenience dependencies - these are functions that return Depends objects
def require_admin():
    """Dependency factory requiring the caller be an **admin user**.

    Admin = ``User.is_admin`` (legacy ``role == "admin"`` **OR** membership
    in the Administrators group) — NOT the bare ``role`` column, so a
    default-install operator who was made admin by being added to
    Administrators (rather than by flipping the legacy role) still passes.

    Resolution goes through ``get_current_user`` (JWT only), which means an
    API key — presented via ``X-API-Key`` or ``Bearer bd_...`` — never
    satisfies this dependency: keys carry no user identity, so they can't be
    admin. Layer this **on top of** ``RequirePermission(...)`` on privileged
    user/group-management writes (upstream Bambuddy security-hardening #1) so
    a non-admin operator who merely holds ``users:update`` / ``groups:update``
    can't self-escalate by editing the Administrators group or minting an
    admin account.
    """

    async def admin_checker(current_user: Annotated[User, Depends(get_current_user)]) -> User:
        if not current_user.is_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Requires admin role",
            )
        return current_user

    return asking(admin_checker, ONLY_AT_HOME)


def RequireAdmin():
    """Dependency that requires the caller be an admin user (``is_admin``)."""
    return Depends(require_admin())


def require_permission(*permissions: str | Permission):
    """Dependency factory that requires user to have ALL specified permissions.

    Accepts both JWT tokens (via Authorization: Bearer header) and API keys
    (via X-API-Key header or Authorization: Bearer bd_xxx; ``is_api_key_token``).

    API keys bypass the per-resource permission check (legacy behavior); their
    access is instead narrowed through the API-key-specific ``can_queue`` /
    ``can_control_printer`` / ``can_read_status`` flags elsewhere, and a key
    with a printer list is held to it here (``core/api_key_scope``).

    Args:
        *permissions: Permission strings or Permission enum values to require

    Returns:
        A dependency function that validates permissions. Returns ``User`` for
        JWT-authenticated requests or ``None`` for API-key requests.
    """
    # Convert Permission enums to strings
    perm_strings = [p.value if isinstance(p, Permission) else p for p in permissions]

    async def permission_checker(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> User | None:
        async with _auth_database_errors(), async_session() as db:
            # Check for API key first (X-API-Key header)
            selected_key = selected_api_key(request, credentials, x_api_key)
            if selected_key is not None:
                key_authority = await _api_key_authority_or_none(request, selected_key)
                if key_authority is None:
                    raise _credentials_exception()
                if key_authority:
                    # GHSA-r2qv-8222-hqg3: gate on the key's scope flags instead
                    # of allowing any valid key unconditionally.
                    await authorize_api_key(db, key_authority.key, perm_strings, authority=key_authority)
                    await enforce_key_scope(db, request, key_authority.key, key_authority.owner)
                    remember_live_authority(request, key_authority, perm_strings)
                    return None  # API key valid + scoped, allow access

            credentials_exception = HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Could not validate credentials",
                headers={"WWW-Authenticate": "Bearer"},
            )

            if credentials is None:
                raise credentials_exception

            token = credentials.credentials
            # Check if it's an API key (bd_, or Bambuddy-era bb_)
            if is_api_key_token(token):
                key_authority = await _api_key_authority_or_none(request, token)
                if key_authority:
                    await authorize_api_key(db, key_authority.key, perm_strings, authority=key_authority)
                    await enforce_key_scope(db, request, key_authority.key, key_authority.owner)
                    remember_live_authority(request, key_authority, perm_strings)
                    return None  # API key valid + scoped, allow access
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid API key",
                    headers={"WWW-Authenticate": "Bearer"},
                )

            try:
                authority = await resolve_jwt_authority(request, token)
            except JWTValidationFailure as exc:
                raise credentials_exception from exc

            if not authority.has_all(*perm_strings):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Missing required permissions: {', '.join(perm_strings)}",
                )
            # N62: a person limited to printers, held to them after the permission passed.
            await enforce_person_scope(db, request, authority.user)
            remember_live_authority(request, authority, perm_strings)
            return authority.user

    return asking(permission_checker, Asks(tuple(perm_strings)))


def RequirePermission(*permissions: str | Permission):
    """Convenience dependency that requires ALL specified permissions."""
    return Depends(require_permission(*permissions))


def RequirePermissionFromBothSides(permission: Permission):
    """``RequirePermission`` at home; from afar the right of the account itself is asked.

    For what shuts the access from afar: the list must not keep out whoever wants to close the farm.
    """
    at_home = require_permission(permission)

    async def permission_checker(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> User | None:
        if not arrived_remote():
            return await at_home(request, credentials, x_api_key)
        async with _auth_database_errors():
            user = await get_current_user(credentials, request)
        if not user.holds(permission.value):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Missing required permissions: {permission.value}")
        return user

    return Depends(asking(permission_checker, Asks(())))


def require_energy_cost_update():
    """Dependency for ``POST /settings/electricity-price`` (upstream Bambuddy
    #1356 / commit ae29a7dc).

    Two accept paths:

    - JWT user with ``SETTINGS_UPDATE`` permission — the standard admin path.
    - API key with ``can_update_energy_cost = True`` — explicit opt-in
      narrowly-scoped to this single endpoint. Since the API-key permission
      allowlist (GHSA-r2qv-8222-hqg3) ``SETTINGS_UPDATE`` is admin-only for
      API keys, so ``PATCH /settings`` now 403s them (it can rewrite SMTP /
      LDAP / MQTT credentials). This endpoint is the sanctioned narrow path
      for Home-Assistant dynamic-tariff integrations to update
      ``energy_cost_per_kwh`` without that blast radius.

    The narrow path:

    * API keys without ``can_update_energy_cost`` get 403 even though a
      valid key was supplied — communicates the operator must opt in
      explicitly on the key's row.
    * Unauthenticated requests get the standard 401.
    """

    async def permission_checker(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
        request: Request = None,
    ) -> User | None:
        async with _auth_database_errors(), async_session():
            credentials_exception = HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Could not validate credentials",
                headers={"WWW-Authenticate": "Bearer"},
            )

            # API-key path — X-API-Key header OR a Bearer API key.
            api_key_value = selected_api_key(request, credentials, x_api_key)

            if api_key_value is not None:
                key_authority = await _api_key_authority_or_none(request, api_key_value)
                if key_authority is None:
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Invalid API key",
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                # Fails closed if the owner has been deactivated. ⚠️ The scope
                # flag itself is NOT narrowed against the owner's permissions
                # the way the general gate is: this door exists precisely
                # because no user permission maps to it (SETTINGS_UPDATE stays
                # denied for keys even when the owner is an administrator).
                if key_authority.owner_required and (key_authority.owner is None or not key_authority.owner.is_active):
                    raise HTTPException(403, "API key owner is deactivated or no longer exists")
                if not key_authority.energy_cost_allowed:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="API key does not have 'update_energy_cost' permission",
                    )
                return None

            # JWT path — standard SETTINGS_UPDATE check.
            if credentials is None:
                raise credentials_exception

            try:
                authority = await resolve_jwt_authority(request, credentials.credentials)
            except JWTValidationFailure as exc:
                raise credentials_exception from exc
            if not authority.has_all(Permission.SETTINGS_UPDATE.value):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Missing required permissions: {Permission.SETTINGS_UPDATE.value}",
                )
            return authority.user

    return asking(permission_checker, Asks((Permission.SETTINGS_UPDATE.value,)))


def require_external_message_sender():
    """Dependency for ``POST /notifications/external-message`` (spec external-app-messages-spec) and
    ``PUT /external-links/badge`` (an app's count on its sidebar link, N45).

    The door is for PROGRAMS: only an API key, and only one its owner allowed to speak
    (``can_send_notifications``, off by default), whose owner is active and may manage notifications
    (``notifications:update``). A browser session is refused -- people are not the senders here. The answer is
    the sender every channel names, so an app's message can never pass for BamDude's own.
    """
    from backend.app.services.external_messages import ExternalSender

    async def sender_checker(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
        request: Request = None,
    ) -> ExternalSender:
        async with _auth_database_errors(), async_session():
            api_key_value = selected_api_key(request, credentials, x_api_key)
            if api_key_value is None:
                if credentials is None:
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Could not validate credentials",
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                raise HTTPException(403, "Only an API key can send external app messages")
            key_authority = await _api_key_authority_or_none(request, api_key_value)
            if key_authority is None:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid API key",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            owner = key_authority.owner
            if owner is None or not owner.is_active:
                raise HTTPException(403, "API key owner is deactivated or no longer exists")
            if not key_authority.notifications_send_allowed:
                raise HTTPException(403, "API key does not have 'send_notifications' permission")
            if not (
                key_authority.owner_is_admin or Permission.NOTIFICATIONS_UPDATE.value in key_authority.owner_permissions
            ):
                raise HTTPException(403, "API key owner may not manage notifications")
            return ExternalSender(
                api_key_id=key_authority.key.id,
                key_name=key_authority.key.name,
                owner_id=owner.id,
                owner_name=owner.username,
            )

    return asking(sender_checker, ONLY_AT_HOME)


def require_any_permission(*permissions: str | Permission):
    """Dependency factory: pass when the user has ANY of the listed permissions.

    Mirror of ``require_permission`` with ``has_any_permission`` instead of
    ``has_all_permissions``. Used by stock-forecasting endpoints so operators
    with the legacy ``inventory:update`` permission keep access without
    needing the new ``inventory:forecast_write`` re-granted, and viewers
    with ``inventory:read`` can still see the panel.
    """
    perm_strings = [p.value if isinstance(p, Permission) else p for p in permissions]

    async def permission_checker(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> User | None:
        async with _auth_database_errors(), async_session() as db:
            selected_key = selected_api_key(request, credentials, x_api_key)
            if selected_key is not None:
                key_authority = await _api_key_authority_or_none(request, selected_key)
                if key_authority is None:
                    raise _credentials_exception()
                if key_authority:
                    # GHSA-r2qv-8222-hqg3: require at least one requested scope.
                    await authorize_api_key(
                        db, key_authority.key, perm_strings, require_any=True, authority=key_authority
                    )
                    await enforce_key_scope(db, request, key_authority.key, key_authority.owner)
                    remember_live_authority(request, key_authority)
                    request.state.live_descriptor = replace(
                        request.state.live_descriptor, any_permissions=tuple(perm_strings)
                    )
                    return None

            credentials_exception = HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Could not validate credentials",
                headers={"WWW-Authenticate": "Bearer"},
            )

            if credentials is None:
                raise credentials_exception

            token = credentials.credentials
            if is_api_key_token(token):
                key_authority = await _api_key_authority_or_none(request, token)
                if key_authority:
                    await authorize_api_key(
                        db, key_authority.key, perm_strings, require_any=True, authority=key_authority
                    )
                    await enforce_key_scope(db, request, key_authority.key, key_authority.owner)
                    remember_live_authority(request, key_authority)
                    request.state.live_descriptor = replace(
                        request.state.live_descriptor, any_permissions=tuple(perm_strings)
                    )
                    return None
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid API key",
                    headers={"WWW-Authenticate": "Bearer"},
                )

            try:
                authority = await resolve_jwt_authority(request, token)
            except JWTValidationFailure as exc:
                raise credentials_exception from exc

            if not authority.has_any(*perm_strings):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Missing any of the required permissions: {', '.join(perm_strings)}",
                )
            await enforce_person_scope(db, request, authority.user)  # N62
            remember_live_authority(request, authority)
            request.state.live_descriptor = replace(request.state.live_descriptor, any_permissions=tuple(perm_strings))
            return authority.user

    return asking(permission_checker, Asks(tuple(perm_strings), any_of=True))


def RequireAnyPermission(*permissions: str | Permission):
    """Convenience dependency that requires ANY of the specified permissions."""
    return Depends(require_any_permission(*permissions))


async def verify_camwall_token(token: str) -> bool:
    """Verify a Cam Wall kiosk token (upstream #2531). Reusable — not consumed.

    Only the matching long-lived scope passes. A bare ``camera_stream`` token is
    refused: those are already in the wild, minted to hand out video, and must
    not gain the ability to enumerate the fleet by name. The 60-minute ephemeral
    token belongs to a logged-in browser, which reaches the same data through
    the ordinary printers API.
    """
    async with _auth_database_errors(), async_session() as db:
        from backend.app.services.long_lived_tokens import verify_token as verify_long_lived

        record = await verify_long_lived(db, token, scope="camwall")
        return record is not None


async def _long_lived_owner_scope(db: AsyncSession, record) -> frozenset[int] | None:
    """The printers a long-lived token's owner reaches (N62) — a token without an owner none."""
    from backend.app.core.printer_scope import author_scope

    if record.user_id is None:
        return frozenset()
    return await author_scope(db, record.user_id)


async def _verified_long_lived_scope(token: str, scope: str) -> tuple[bool, frozenset[int] | None]:
    """Is ``token`` a valid long-lived token of ``scope``, and which printers its owner reaches."""
    async with _auth_database_errors(), async_session() as db:
        from backend.app.services.long_lived_tokens import verify_token as verify_long_lived

        record = await verify_long_lived(db, token, scope=scope)
        if record is None:
            return False, frozenset()
        return True, await _long_lived_owner_scope(db, record)


def require_camwall_token():
    """Dependency that validates a Cam Wall token passed as ``?token=``.

    Auth is always on here, so unlike upstream there is no "if enabled" escape:
    the token is always required. The wall shows the printers the token's owner
    reaches (N62): their scope is the request's, for the routes to narrow by.
    """

    async def checker(token: str | None = None, request: Request = None) -> None:
        reject_key_on_token_only_door(request)
        valid, owner_scope = await _verified_long_lived_scope(token, "camwall") if token else (False, None)
        if not valid:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Valid Cam Wall token required. Create one under Settings > Camera with the 'Cam Wall' scope.",
            )
        from backend.app.core.printer_scope import set_request_scope

        set_request_scope(request, owner_scope, "person")

    return asking(checker, ONLY_AT_HOME)


async def verify_overlay_token(token: str) -> bool:
    """Verify a streaming-overlay token (upstream #2613). Reusable — not consumed.

    Only the matching long-lived scope passes. The overlay status feed names the
    file being printed, so it must not be reachable by a bare ``camera_stream``
    token (handed out for video alone). The 60-minute ephemeral token belongs to
    a logged-in browser, which reaches the same data through the ordinary
    printers API and has no need of this endpoint.
    """
    async with _auth_database_errors(), async_session() as db:
        from backend.app.services.long_lived_tokens import verify_token as verify_long_lived

        record = await verify_long_lived(db, token, scope="overlay")
        return record is not None


def require_overlay_token():
    """Dependency that validates a streaming-overlay token passed as ``?token=``.

    Used by the read-only overlay status feed (upstream #2613), which OBS — or
    any embed with no login session — loads with the token in the URL because it
    has no JWT to carry. Auth is always on here, so unlike upstream there is no
    "if enabled" escape: the token is always required.
    """

    async def checker(token: str | None = None, request: Request = None) -> None:
        reject_key_on_token_only_door(request)
        valid, owner_scope = await _verified_long_lived_scope(token, "overlay") if token else (False, None)
        if not valid:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=(
                    "Valid overlay token required. Create one under Settings > Camera "
                    "with the 'Streaming Overlay' scope."
                ),
            )
        # N62 (r1 B01): the overlay names the file being printed — only on the owner's printers.
        from backend.app.core.printer_scope import allows, set_request_scope

        set_request_scope(request, owner_scope, "person")
        raw = request.path_params.get("printer_id") if request is not None else None
        if raw is not None and not allows(owner_scope, int(raw)):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Printer not found")

    return asking(checker, ONLY_AT_HOME)


def require_camera_stream_token():
    """Dependency that validates a camera-stream token passed as ``?token=...``.

    The token door of :func:`require_camera_token_or_headers`, for camera endpoints loaded via
    ``<img>`` / ``<video>`` tags — those can't send Authorization headers, so the frontend obtains a
    token from ``POST /printers/camera/stream-token`` and appends it to the URL.

    Camera routes only. Every other picture takes a media token
    (``require_media_*``): minting a camera token costs ``camera:view``, which no
    thumbnail should need, and it names nobody, so no ownership can be checked.
    """

    async def checker(token: str | None = None, request: Request = None) -> None:
        printer_id = request.path_params.get("printer_id") if request is not None else None
        if printer_id is not None:
            printer_id = int(printer_id)
        if not token or not await verify_camera_stream_token(token, printer_id=printer_id, request=request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=(
                    "Valid camera stream token required. Obtain one from POST /api/v1/printers/camera/stream-token"
                ),
            )

    return asking(checker, Asks((Permission.CAMERA_VIEW.value,)))


@dataclass(frozen=True, repr=False)
class CameraKeyIdentity:
    """An authenticated incarnation, without the raw credential or a request/session reference."""

    key_id: int
    identity: str
    key_hash: str
    owner_id: int | None
    capture: FrozenAuthority | None = None


@dataclass(frozen=True)
class CameraAccess:
    """How a camera request was let in: ``api_key`` streams run on a lease (OrcaBamDude spec r2 §11)."""

    via: str  # "token" | "headers"
    api_key: bool = False
    key_identity: CameraKeyIdentity | None = None


def require_camera_token_or_headers():
    """A camera gate with two doors, never one falling back on the other — a printer's stream, snapshot
    and plate-detection reference picture, a standalone camera's stream and snapshot (upstream #3707).

    With auth headers (``X-API-Key``, or ``Authorization``): the ordinary ``camera:view`` gate -- an API key's
    ``can_read_status`` scope, its owner's ceiling and its printer list hold, and an invalid header is refused even
    when a valid ``?token=`` rides along. Without headers: the existing ``?token=`` from
    ``POST /printers/camera/stream-token``, for ``<img>`` tags that cannot send headers.
    """
    # Named in the closure, as every permission gate's is: the scope-coverage walk reads it there.
    perm_strings = [Permission.CAMERA_VIEW.value]
    token_checker = require_camera_stream_token()

    async def checker(
        request: Request,
        token: str | None = None,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> CameraAccess:
        key_header = "x-api-key" in request.headers or x_api_key is not None
        if key_header or "authorization" in request.headers or credentials is not None:
            header_checker = require_permission(*perm_strings)
            # Header presence selects the door even when HTTPBearer parsed a malformed value as None.
            # An explicit key header owns this attempt; it cannot fall back to another credential.
            await header_checker(request=request, credentials=None if key_header else credentials, x_api_key=x_api_key)
            bearer = credentials.credentials if credentials is not None else None
            credential = x_api_key if key_header else (bearer if is_api_key_token(bearer) else None)
            identity = None
            if credential:
                # The permission gate completed this request's cached validation; no second hash/audit write.
                key = (await resolve_api_key_authority(request, credential)).key
                identity = CameraKeyIdentity(
                    key.id, key.connector_identity, key.key_hash, key.user_id, capture_key(key)
                )
            return CameraAccess(via="headers", api_key=credential is not None, key_identity=identity)
        await token_checker(token=token, request=request)
        return CameraAccess(via="token")

    return asking(checker, Asks(tuple(perm_strings)))


async def _media_token_person_scope(request: Request, user: User) -> None:
    """A media token names its person: they are held to their printers exactly as their headers
    would be (N62 r1 B01) — the scanner over the path, query and the things it names (an archive)."""
    async with _auth_database_errors(), async_session() as db:
        await enforce_person_scope(db, request, user)


def require_media_permission(*permissions: str | Permission):
    """Media-route dependency for a resource with no per-row ownership (audit D9 a2).

    ``?token=`` — a media token (the ``<img>`` case): the user it names must hold
    ALL of *permissions*. Otherwise the ordinary headers, through
    :func:`require_permission` unchanged — so API-key scopes and a key's printer
    list hold here exactly as on the resource's other routes. Returns the
    ``User``, or ``None`` for an API key.
    """
    perm_strings = [p.value if isinstance(p, Permission) else p for p in permissions]
    header_checker = require_permission(*permissions)

    async def media_checker(
        request: Request,
        token: str | None = None,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> User | None:
        if token and selected_api_key(request, credentials, x_api_key) is None:
            authority = await _media_token_authority(token)
            if not authority.has_all(*perm_strings):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Missing required permissions: {', '.join(perm_strings)}",
                )
            await _media_token_person_scope(request, authority.user)
            remember_live_authority(request, authority, perm_strings)
            return authority.user
        return await header_checker(request=request, credentials=credentials, x_api_key=x_api_key)

    return asking(media_checker, Asks(tuple(perm_strings)))


def require_media_any_permission(*permissions: str | Permission):
    """:func:`require_media_permission` for a picture that is a LABEL in several domains — a
    product's cover in its catalog card, an order line and a stock row (WS-13 E13 CAT-18):
    the token's user, or the headers, need ANY of *permissions*."""
    perm_strings = [p.value if isinstance(p, Permission) else p for p in permissions]
    header_checker = require_any_permission(*permissions)

    async def media_checker(
        request: Request,
        token: str | None = None,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> User | None:
        if token and selected_api_key(request, credentials, x_api_key) is None:
            authority = await _media_token_authority(token)
            if not authority.has_any(*perm_strings):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Missing any of the required permissions: {', '.join(perm_strings)}",
                )
            await _media_token_person_scope(request, authority.user)
            remember_live_authority(request, authority)
            request.state.live_descriptor = replace(request.state.live_descriptor, any_permissions=tuple(perm_strings))
            return authority.user
        return await header_checker(request=request, credentials=credentials, x_api_key=x_api_key)

    return asking(media_checker, Asks(tuple(perm_strings), any_of=True))


def require_media_ownership_permission(all_permission: str | Permission, own_permission: str | Permission):
    """Media-route dependency for an ownership-scoped resource (audit D9 a2).

    The reason a media token names its user: it returns the same
    ``(user, can_read_all)`` pair as :func:`require_ownership_permission`, so a
    picture route hands it to the ``_ensure_*_visible`` gate its header-read
    siblings already use instead of serving any row to any holder. Header
    callers go through :func:`require_ownership_permission` unchanged.
    """
    all_perm = all_permission.value if isinstance(all_permission, Permission) else all_permission
    own_perm = own_permission.value if isinstance(own_permission, Permission) else own_permission
    header_checker = require_ownership_permission(all_permission, own_permission)

    async def media_checker(
        request: Request,
        token: str | None = None,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> tuple[User | None, bool]:
        if token and selected_api_key(request, credentials, x_api_key) is None:
            authority = await _media_token_authority(token)
            if authority.has_all(all_perm):
                await _media_token_person_scope(request, authority.user)
                remember_live_authority(request, authority, [all_perm])
                return authority.user, True
            if authority.has_all(own_perm):
                await _media_token_person_scope(request, authority.user)
                remember_live_authority(request, authority, [own_perm])
                return authority.user, False
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing permission: {own_perm} or {all_perm}",
            )
        return await header_checker(request=request, credentials=credentials, x_api_key=x_api_key)

    return asking(media_checker, Asks((all_perm, own_perm), any_of=True))


RequireOverlayToken = Depends(require_overlay_token())
RequireCamWallToken = Depends(require_camwall_token())


LibraryNameScope = Literal["all", "own", "none"]


async def library_name_scope(request: Request | None, db: AsyncSession, user: User | None) -> LibraryNameScope:
    """Which library files' NAMES this caller may learn (WS-13 E1 LV1).

    The answer ``require_ownership_permission(LIBRARY_READ_ALL, LIBRARY_READ_OWN)``
    gives, without its refusal: a user with ``library:read_all`` → ``all``, else with
    ``library:read_own`` → ``own``, else ``none`` — the legacy ``library:read`` opens
    nothing by itself, as in the library's own routes. An API key → ``all`` when its
    scope AND its owner pass ``library:read_all`` exactly as ``_check_apikey_permissions``
    decides, else ``none``. The credential is read the way the gates read it (the
    X-API-Key header first, then a Bearer key or JWT); the per-request authority
    caches mean nothing is validated twice. Routes outside the library that show a
    file's name — the product catalog's search, a plate list — ask this, never
    ``products:read`` alone.
    """
    if request is None:
        return "none"
    all_perm = Permission.LIBRARY_READ_ALL.value
    own_perm = Permission.LIBRARY_READ_OWN.value

    async def key_scope(credential: str) -> LibraryNameScope | None:
        authority = await _api_key_authority_or_none(request, credential)
        if authority is None:
            return None
        try:
            await authorize_api_key(db, authority.key, [all_perm], authority=authority)
        except HTTPException:
            return "none"
        return "all"

    selected_key = selected_api_key(request)
    if selected_key is not None:
        return await key_scope(selected_key) or "none"
    header = request.headers.get("Authorization") or ""
    scheme, _, token = header.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return "none"
    if is_api_key_token(token):
        return await key_scope(token) or "none"
    try:
        authority = await resolve_jwt_authority(request, token)
    except JWTValidationFailure:
        return "none"
    if authority.has_all(all_perm):
        return "all"
    if authority.has_all(own_perm):
        return "own"
    return "none"


def require_ownership_permission(
    all_permission: str | Permission,
    own_permission: str | Permission,
):
    """Dependency factory for ownership-based permission checks.

    - User with ``all_permission`` can modify any item
    - User with ``own_permission`` can only modify items where created_by_id == user.id
    - Ownerless items (created_by_id = null) require ``all_permission``
    - API keys (via X-API-Key header or Bearer bd_xxx) get full access (can_modify_all=True)

    Returns:
        A dependency function that returns (user, can_modify_all).
        - can_modify_all=True: user can modify any item
        - can_modify_all=False: user can only modify their own items
    """
    all_perm = all_permission.value if isinstance(all_permission, Permission) else all_permission
    own_perm = own_permission.value if isinstance(own_permission, Permission) else own_permission

    async def checker(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> tuple[User | None, bool]:
        """Returns (user, can_modify_all)."""
        async with _auth_database_errors(), async_session() as db:
            # Check for API key first (X-API-Key header)
            selected_key = selected_api_key(request, credentials, x_api_key)
            if selected_key is not None:
                key_authority = await _api_key_authority_or_none(request, selected_key)
                if key_authority is None:
                    raise _credentials_exception()
                if key_authority:
                    # GHSA-r2qv-8222-hqg3: previously any valid key received
                    # (None, True) — a "queue-only" key could delete any user's
                    # archives / library files / queue items. OWN and ALL map to
                    # the same scope flag, so gating on ``all_perm`` is correct;
                    # keys have no per-row ownership identity so a passing key
                    # keeps can_modify_all=True.
                    await authorize_api_key(db, key_authority.key, [all_perm], authority=key_authority)
                    await enforce_key_scope(db, request, key_authority.key, key_authority.owner)
                    remember_live_authority(request, key_authority, [all_perm])
                    return None, True

            # Check for Bearer token (could be JWT or API key)
            if credentials is not None:
                token = credentials.credentials
                # Check if it's an API key (bd_, or Bambuddy-era bb_)
                if is_api_key_token(token):
                    key_authority = await _api_key_authority_or_none(request, token)
                    if key_authority:
                        await authorize_api_key(db, key_authority.key, [all_perm], authority=key_authority)
                        await enforce_key_scope(db, request, key_authority.key, key_authority.owner)
                        remember_live_authority(request, key_authority, [all_perm])
                        return None, True
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Invalid API key",
                        headers={"WWW-Authenticate": "Bearer"},
                    )

                try:
                    authority = await resolve_jwt_authority(request, token)
                except JWTValidationFailure as exc:
                    raise _credentials_exception() from exc

                if authority.has_all(all_perm):
                    await enforce_person_scope(db, request, authority.user)  # N62
                    remember_live_authority(request, authority, [all_perm])
                    return authority.user, True
                if authority.has_all(own_perm):
                    await enforce_person_scope(db, request, authority.user)  # N62
                    remember_live_authority(request, authority, [own_perm])
                    return authority.user, False

                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Missing permission: {own_perm} or {all_perm}",
                )

            # No credentials provided
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
                headers={"WWW-Authenticate": "Bearer"},
            )

    return asking(checker, Asks((all_perm, own_perm), any_of=True))


@dataclass(frozen=True)
class RequestCredentials:
    """The request's own credentials, for a route that asks a SECOND gate only in
    some cases — a library write that changes a file's product links needs
    ``products:update`` too (WS-13 E13 B02).

    :meth:`check` calls a checker a ``require_*`` factory returned, with these
    credentials, exactly as ``Depends`` would (``routes/monitor.py`` does it by
    hand): the second gate is the canonical one — an API key answers for its scope
    AND its owner by either header, a JWT for its user, and a refusal is the gate's
    own 403. Build the checker once, at module level.
    """

    request: Request
    credentials: HTTPAuthorizationCredentials | None
    x_api_key: str | None

    async def capture(self) -> FrozenAuthority:
        return await capture_request_authority(self.request, self.credentials, self.x_api_key)

    async def check(self, gate: Callable[..., Awaitable[Any]]) -> Any:
        return await gate(request=self.request, credentials=self.credentials, x_api_key=self.x_api_key)

    async def allows(self, gate: Callable[..., Awaitable[Any]]) -> bool:
        """:meth:`check` without the refusal — a read mask asks "may this caller see it?"
        of the very gate a route would ask (WS-13 E13). The gate's 403 is "no"; any other
        failure (401, a broken gate) is not a mask decision and propagates."""
        try:
            await self.check(gate)
        except HTTPException as refused:
            if refused.status_code == 403:
                return False
            raise
        return True


async def request_credentials(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> RequestCredentials:
    """Dependency: the request's credentials as a :class:`RequestCredentials`."""
    return RequestCredentials(request, credentials, x_api_key)


_key_audit_times: OrderedDict[str, float] = OrderedDict()


def reserve_audit_attempt(cache, identity, now, *, limit=10000):
    """Bounded monotonic LRU for audit attempts only, never credential grants."""
    due = now >= cache.get(identity, float("-inf"))
    cache[identity] = now + 60 if due else cache[identity]
    cache.move_to_end(identity)
    while len(cache) > limit:
        cache.popitem(last=False)
    return due


async def _audit_key_use(capture, key_hash):
    from sqlalchemy import update

    loop = asyncio.get_running_loop()
    identity = capture.key_identity
    if not reserve_audit_attempt(_key_audit_times, identity, loop.time()):
        return
    try:
        async with async_session() as db:
            auth_runtime.track_transaction(db)
            await db.execute(
                update(APIKey)
                .where(
                    APIKey.connector_identity == identity,
                    APIKey.owner_identity == capture.account_identity,
                    APIKey.key_hash == key_hash,
                    APIKey.enabled.is_(True),
                    APIKey.contract_version == 1,
                    APIKey.retired_at.is_(None),
                    APIKey.retired_reason.is_(None),
                )
                .values(last_used=utcnow())
            )
            await db.commit()
    except AUTH_DATABASE_FAILURES:
        logger.warning("API key usage audit unavailable")


async def capture_request_authority(request, credentials=None, x_api_key=None):
    explicit_key = x_api_key if x_api_key is not None else request.headers.get("x-api-key")
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    bearer = (
        credentials.credentials if credentials is not None else value.strip() if scheme.lower() == "bearer" else None
    )
    if "x-api-key" in request.headers or x_api_key is not None or is_api_key_token(bearer):
        credential = explicit_key if "x-api-key" in request.headers or x_api_key is not None else bearer
        try:
            return (await resolve_api_key_authority(request, credential or "")).capture
        except APIKeyValidationFailure as exc:
            if exc.reason == "overloaded":
                raise HTTPException(503, "API key validation is busy") from exc
            raise refused() from exc
    if not bearer:
        raise refused()
    try:
        return (await resolve_jwt_authority(request, bearer)).capture
    except JWTValidationFailure as exc:
        raise refused() from exc


async def _mint_ephemeral(authority, token_type, ttl, *, nonce=None, required_permissions=()):
    async with _auth_database_errors(), async_session() as db:
        proof = await guard_accounts(db, [authority])
        principal = await validate_captured(db, authority, required_permissions=required_permissions, proof=proof)
        token = secrets.token_urlsafe(24)
        now = utcnow()
        db.add(
            AuthEphemeralToken(
                token=token,
                token_type=token_type,
                username=principal.user.username,
                nonce=nonce,
                created_at=now,
                expires_at=now + ttl,
                **binding(principal.capture),
            )
        )
        await db.commit()
        return token


async def resolve_ephemeral_authority(
    token, token_type, *, resource_key=None, consume=False, required_permissions=(), printer_id=None
):
    async with _auth_database_errors(), async_session() as db:
        auth_runtime.track_transaction(db)
        row = (
            await db.execute(
                select(AuthEphemeralToken).where(
                    AuthEphemeralToken.token == token,
                    AuthEphemeralToken.token_type == token_type,
                    AuthEphemeralToken.expires_at > utcnow(),
                )
            )
        ).scalar_one_or_none()
        if row is None or (resource_key is not None and row.nonce != resource_key):
            raise refused()
        capture = capture_ephemeral(row)
        row_id = row.id
        proof = await guard_accounts(db, [capture]) if consume else None
        principal = await validate_captured(
            db, capture, required_permissions=required_permissions, printer_id=printer_id, proof=proof
        )
        check_side(principal)
        # An initial SELECT is only a candidate. Guard/authority reads can
        # suspend past expiry, deletion or numeric-PK reuse by another token.
        criteria = [
            AuthEphemeralToken.id == row_id,
            AuthEphemeralToken.token == token,
            AuthEphemeralToken.token_type == token_type,
            AuthEphemeralToken.expires_at > utcnow(),
            *binding_conditions(capture),
        ]
        if resource_key is not None:
            criteria.append(AuthEphemeralToken.nonce == resource_key)
        if consume:
            result = await db.execute(delete(AuthEphemeralToken).where(*criteria).returning(AuthEphemeralToken.id))
            if result.scalar_one_or_none() is None:
                raise refused()
            await db.commit()
        elif await db.scalar(select(AuthEphemeralToken.id).where(*criteria)) is None:
            raise refused()
        principal.user._auth_capture = principal.capture
        principal.user._auth_source = principal.auth_source
        principal.user._auth_expires = row.expires_at
        return principal


async def authenticate_websocket_authority(token, *, details=False):
    try:
        principal = await resolve_ephemeral_authority(
            token, TokenType.WEBSOCKET, required_permissions=(Permission.WEBSOCKET_CONNECT.value,)
        )
        # A key/token's owner remains part of its immutable lifetime binding,
        # but only browser sessions are a person's private live channel.
        if details:
            return principal
        personal_user_id = principal.user.id if principal.capture.kind == "session" else None
        return principal.capture, personal_user_id
    except HTTPException as exc:
        if exc.status_code == 401:
            return None
        raise


async def verify_password_async(password: str, hashed: str) -> bool:
    # Same bounded, owned off-loop hashing policy as raw integration keys.
    try:
        result = await asyncio.shield(auth_runtime.spawn(_scan_api_key(password, [(0, hashed)])))
    except APIKeyValidationFailure as exc:
        raise HTTPException(503, "Credential verification is busy") from exc
    return result is not None


async def hash_password_async(password: str) -> str:
    async def run():
        admission, workers = _key_gates()
        if admission.locked():
            raise HTTPException(503, "Credential hashing is busy")
        await admission.acquire()
        try:
            try:
                await asyncio.wait_for(workers.acquire(), 2)
            except TimeoutError as exc:
                raise HTTPException(503, "Credential hashing is busy") from exc
            try:
                return await asyncio.to_thread(get_password_hash, password)
            finally:
                workers.release()
        finally:
            admission.release()

    return await asyncio.shield(auth_runtime.spawn(run()))
