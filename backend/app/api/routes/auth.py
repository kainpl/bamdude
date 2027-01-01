import asyncio
import os
import secrets
from datetime import timedelta
from typing import Annotated

import jwt
from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials
from jwt.exceptions import PyJWTError as JWTError
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.api.routes.settings import get_external_login_url
from backend.app.core.admin_membership import LAST_ADMIN_DEMOTION, require_other_active_admin
from backend.app.core.auth import (
    ALGORITHM,
    REFRESH_TOKEN_COOKIE_NAME,
    REFRESH_TOKEN_COOKIE_PATH,
    SECRET_KEY,
    JWTValidationFailure,
    Permission,
    RequireAdmin,
    RequireAnyPermission,
    RequirePermission,
    _validate_api_key,
    apikey_effective_permissions,
    authenticate_user,
    authenticate_user_by_email,
    create_media_token,
    create_websocket_token,
    get_auth_db,
    get_current_active_user,
    get_user_by_email,
    get_user_by_username,
    has_any_admin,
    hash_client_secret,
    hash_password_async,
    is_api_key_token,
    refresh_cookie_secure_flag,
    resolve_apikey_owner,
    resolve_jwt_authority,
    security,
    verify_and_consume_refresh_token,
)
from backend.app.core.auth_lifetime import (
    AccountCapture,
    FrozenAuthority,
    VerifiedOutcome,
    binding,
    binding_conditions,
    capture_account,
    capture_ephemeral,
    guard_accounts,
    refused,
    stage_end_sessions,
    stage_revoke_session,
    stage_session,
    utcnow,
    validate_captured,
)
from backend.app.core.auth_runtime import auth_runtime
from backend.app.core.oidc_env import env_bool
from backend.app.core.permissions import DEFAULT_GROUPS
from backend.app.core.remote_arrival import arrived_remote
from backend.app.models.auth_ephemeral import AuthEphemeralToken, TokenType
from backend.app.models.auth_session import AuthSession
from backend.app.models.group import Group
from backend.app.models.settings import Settings
from backend.app.models.user import ADMIN_GROUP_NAME, User
from backend.app.schemas.auth import (
    EncryptionRowCounts,
    EncryptionStatusResponse,
    ForgotPasswordConfirmRequest,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    GroupBrief,
    LDAPProvisionRequest,
    LDAPSearchResultResponse,
    LoginRequest,
    LoginResponse,
    RemoteView,
    ResetPasswordRequest,
    ResetPasswordResponse,
    SetupRequest,
    SetupResponse,
    SMTPSettings,
    SMTPSettingsRead,
    SMTPSettingsUpdate,
    TestSMTPRequest,
    TestSMTPResponse,
    UserResponse,
)
from backend.app.schemas.settings import AppSettingsUpdate
from backend.app.services.email_service import (
    create_password_reset_email_from_template,
    create_password_reset_link_email_from_template,
    generate_secure_password,
    get_smtp_settings,
    save_smtp_settings,
    send_email,
)
from backend.app.services.remote_access import rules
from backend.app.services.remote_access.page import own_page


def _user_to_response(user: User) -> UserResponse:
    """Convert a User model to UserResponse schema."""
    from backend.app.core.printer_scope import user_restricted

    return UserResponse(
        id=user.id,
        username=user.username,
        email=user.email,
        role=user.role,
        is_active=user.is_active,
        is_admin=user.is_admin,
        auth_source=getattr(user, "auth_source", "local"),
        groups=[GroupBrief(id=g.id, name=g.name) for g in user.groups],
        permissions=sorted(user.get_permissions()),
        printers_restricted=user_restricted(user),
        created_at=user.created_at.isoformat(),
    )


async def _issue_refresh_cookie(db, response, request, *, verified: VerifiedOutcome, remember_me: bool, family_id=None):
    issued = await stage_session(db, verified, remember_me=remember_me, existing_sid=family_id, remote=arrived_remote())
    kwargs = {
        "key": REFRESH_TOKEN_COOKIE_NAME,
        "value": issued.raw_refresh,
        "httponly": True,
        "secure": refresh_cookie_secure_flag(request),
        "samesite": "lax",
        "path": REFRESH_TOKEN_COOKIE_PATH,
    }
    if remember_me:
        kwargs["max_age"] = issued.refresh_max_age
    # Caller must commit before this response is returned; cookies never leave on failed commit.
    response.set_cookie(**kwargs)
    return issued


def _clear_refresh_cookie(response: Response, request: Request) -> None:
    """Match ``_issue_refresh_cookie`` attributes so the browser recognises
    this as the same cookie and evicts it (cookie identity = name + path +
    domain). Missing ``Secure`` / ``SameSite`` on the clear would leave the
    original sitting in the jar on some browsers.
    """
    response.delete_cookie(
        key=REFRESH_TOKEN_COOKIE_NAME,
        path=REFRESH_TOKEN_COOKIE_PATH,
        httponly=True,
        secure=refresh_cookie_secure_flag(request),
        samesite="lax",
    )


async def _api_key_to_user_response(db: AsyncSession, api_key) -> UserResponse:
    """What ``/auth/me`` tells a caller holding an API key.

    ⚠️ This used to answer with a synthetic administrator: ``id=0``,
    ``role="admin"``, ``is_admin=True`` and every permission in the enum. That
    was wrong in both directions. A key cannot perform administrative
    operations at all — the gate denies every permission outside the scope
    allowlist — so a client building its UI from this response (which is
    exactly what a native client does) rendered admin actions that 403 on use,
    and had no way to learn the id its own prints are filed under.

    Now: identity comes from the key's owner, and ``permissions`` is the set
    the key can genuinely exercise. ``is_admin`` is always False because no key
    reaches an administrative route regardless of who owns it.

    Legacy keys predating per-user ownership (``user_id IS NULL``) have no
    identity to report, so they keep ``id=0`` and the ``api-key:`` username —
    but they stop claiming admin. ``created_at`` describes the credential in
    both branches, unchanged.
    """
    # ⚠️ The same resolution the permission gate uses, so what is reported here
    # and what is enforced there cannot drift — including the 403 when the
    # owner has been deactivated, which makes the key dead rather than
    # anonymous.
    owner = await resolve_apikey_owner(db, api_key)
    from backend.app.core.printer_scope import key_list, user_restricted

    return UserResponse(
        id=owner.id if owner else 0,
        username=owner.username if owner else f"api-key:{api_key.key_prefix}",
        # Withheld on purpose: the owner's email is not needed to resolve
        # identity, and this response is reachable by anyone holding the key.
        email=None,
        # Deprecated free-text field; "user" is the existing value meaning "not
        # an admin". Inventing an "api_key" role here would put a third value
        # into a field callers compare against string literals.
        role="user",
        is_active=True,
        is_admin=False,
        auth_source=getattr(owner, "auth_source", "local") if owner else "local",
        # The key is not a group member — listing the owner's groups would
        # imply capabilities the key does not inherit.
        groups=[],
        permissions=apikey_effective_permissions(api_key, owner),
        printers_restricted=key_list(api_key) is not None or user_restricted(owner),
        created_at=api_key.created_at.isoformat(),
    )


# ---------------------------------------------------------------------------
# §18.5 M-R9-A: Real client IP resolution for rate limiting behind reverse proxies.
# Set TRUSTED_PROXY_IPS (comma-separated) to enable X-Forwarded-For trust.
# Without this env var client.host is used directly (safe default for direct-deploy).
# ---------------------------------------------------------------------------
_TRUSTED_PROXY_IPS: frozenset[str] = frozenset(
    ip.strip() for ip in os.environ.get("TRUSTED_PROXY_IPS", "").split(",") if ip.strip()
)


# #1589 / G8-H1: read at call time, not import time, so tests can monkeypatch
# os.environ between cases without re-importing the module.
def _local_login_env_bypass() -> bool:
    """True when BAMDUDE_LOCAL_LOGIN is set truthy. Bypasses the local_login_enabled
    DB gate on /auth/login AND /auth/forgot-password so a server admin can recover an
    install whose SSO provider is unreachable.

    ``strict=False`` deliberately. This is the recovery path for an install
    nobody can log into — a typo in the value must fall back to "off" rather
    than raise, which on a request path would be a 500 on the login endpoint
    itself. The env-config reader is strict for the opposite reason: there a
    rejected value skips a startup config and is loudly logged.
    """
    return env_bool("BAMDUDE_LOCAL_LOGIN", False, strict=False)


def _get_client_ip(request: Request) -> str:
    """Return the real client IP for rate-limiting purposes.

    When ``TRUSTED_PROXY_IPS`` is configured and the direct TCP peer is a
    trusted proxy, ``X-Forwarded-For`` is evaluated right-to-left: the
    rightmost IP that is NOT itself a trusted proxy is the true client
    address (M-R10-A fix for multi-hop nginx chains). Standard nginx with
    ``proxy_add_x_forwarded_for`` appends the client IP, so the rightmost
    entry that isn't a known proxy is always the real caller.

    Falls back to ``request.client.host`` when ``TRUSTED_PROXY_IPS`` is
    unset (direct deployment without a reverse proxy).
    """
    # I5: per-request unique token instead of "unknown" when the transport has
    # no client address — prevents collision with any literal username and
    # prevents all such requests from sharing a single rate-limit bucket.
    direct_ip = request.client.host if request.client else f"__no_ip_{secrets.token_hex(8)}__"
    if _TRUSTED_PROXY_IPS and direct_ip in _TRUSTED_PROXY_IPS:
        forwarded_for = request.headers.get("X-Forwarded-For", "")
        ips = [ip.strip() for ip in forwarded_for.split(",") if ip.strip()]
        for ip in reversed(ips):
            if ip not in _TRUSTED_PROXY_IPS:
                return ip
        if ips:
            return ips[0]
    return direct_ip


router = APIRouter(prefix="/auth", tags=["authentication"])


# One hour: long enough for a mail server to be slow and a person to be busy,
# short enough that a link left in an inbox is not a standing key to the
# account.
PASSWORD_RESET_TOKEN_TTL = timedelta(hours=1)


async def create_password_reset_token(db, username: str):
    user = await get_user_by_username(db, username)
    if user is None:
        raise refused()
    capture = capture_account(user)
    await guard_accounts(db, [capture])
    await db.execute(
        delete(AuthEphemeralToken).where(
            AuthEphemeralToken.account_identity == capture.account_identity,
            AuthEphemeralToken.token_type == TokenType.PASSWORD_RESET,
        )
    )
    raw = secrets.token_urlsafe(48)
    db.add(
        AuthEphemeralToken(
            token=hash_client_secret(raw),
            token_type=TokenType.PASSWORD_RESET,
            username=user.username,
            expires_at=utcnow() + timedelta(hours=1),
            **binding(capture),
        )
    )
    await db.commit()
    return raw


async def consume_password_reset_token(db, raw: str):
    row = (
        await db.execute(
            select(AuthEphemeralToken).where(
                AuthEphemeralToken.token == hash_client_secret(raw),
                AuthEphemeralToken.token_type == TokenType.PASSWORD_RESET,
                AuthEphemeralToken.expires_at > utcnow(),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    try:
        capture = capture_ephemeral(row, pending=True)
        proof = await guard_accounts(db, [capture])
        principal = await validate_captured(db, capture, proof=proof)
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
        return None
    spent = await db.execute(
        delete(AuthEphemeralToken)
        .where(
            AuthEphemeralToken.id == row.id,
            AuthEphemeralToken.token == hash_client_secret(raw),
            AuthEphemeralToken.token_type == TokenType.PASSWORD_RESET,
            AuthEphemeralToken.expires_at > utcnow(),
            *binding_conditions(capture),
        )
        .returning(AuthEphemeralToken.id)
    )
    return principal.user.username if spent.scalar_one_or_none() is not None else None


def is_password_reset_available(*, smtp_configured: bool, local_login_enabled: bool) -> bool:
    """Whether self-service recovery can work on this install.

    The one definition of that rule. ``/auth/advanced-auth/status`` reports it
    and the login page hides its "Forgot password?" link on it, so the offer on
    screen and the answer from ``/auth/forgot-password`` cannot drift apart —
    they did, and the link kept promising an e-mail the API would refuse.

    ⚠️ Deliberately NOT gated on ``advanced_auth_enabled``. That setting bundles
    three unrelated things — generated passwords for new users, login by
    e-mail, and per-user notification mail — and tying recovery to it meant an
    operator who had configured SMTP and tested it still got a 400. What
    recovery actually needs is a way to send mail, and a local password worth
    resetting; those are the two conditions, and they are the two the route
    itself refuses on.
    """
    return smtp_configured and local_login_enabled


async def is_advanced_auth_enabled(db: AsyncSession) -> bool:
    """Check if advanced authentication is enabled."""
    result = await db.execute(select(Settings).where(Settings.key == "advanced_auth_enabled"))
    setting = result.scalar_one_or_none()
    if setting is None:
        return False
    return setting.value.lower() == "true"


async def set_advanced_auth_enabled(db: AsyncSession, enabled: bool) -> None:
    """Set advanced authentication enabled status."""
    from backend.app.core.db_dialect import upsert_setting

    await upsert_setting(db, Settings, "advanced_auth_enabled", "true" if enabled else "false")


async def set_setup_completed(db: AsyncSession, completed: bool) -> None:
    """Set setup completed status.

    ⚠️ Through ``upsert_setting``, never a hand-rolled ON CONFLICT. This used to
    build the statement with ``dialects.sqlite.insert`` whatever the backend
    was, and on PostgreSQL the compiler is handed a SQLite
    ``OnConflictDoUpdate`` and raises on ``constraint_target``. That took out
    first-run setup completely — ``POST /auth/setup`` answered 500, so a fresh
    PostgreSQL install could not create its admin at all. It stayed hidden
    because every earlier PostgreSQL run migrated an existing SQLite database,
    where setup was already marked complete and this line never ran.
    """
    from backend.app.core.db_dialect import upsert_setting

    await upsert_setting(db, Settings, "setup_completed", "true" if completed else "false")
    # Note: Don't commit here - let get_db handle it or commit explicitly in the route


@router.post("/setup", response_model=SetupResponse)
async def setup_auth(request: SetupRequest, db: AsyncSession = Depends(get_auth_db)):
    """First-time setup: create the initial admin user and auto-login.

    Public endpoint - intentionally unauthenticated, because the system has no
    admin yet. Once any admin exists, subsequent requests are rejected with 403.
    """
    import logging

    logger = logging.getLogger(__name__)

    replacement_hash = await hash_password_async(request.admin_password)
    try:
        # Block re-runs once an admin exists. This is the sole gate - we don't
        # read any "setup_completed" flag, because the admin-count is the real
        # source of truth (a stale flag with zero admins would otherwise lock
        # the system out).
        if await has_any_admin(db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Setup has already been completed. An admin user already exists.",
            )

        if not request.admin_username.strip() or not request.admin_password:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Admin username and password are required",
            )

        # Username collision guard - safe to run even before setup completes.
        existing_user = await get_user_by_username(db, request.admin_username)
        if existing_user:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="User with this username already exists",
            )

        # Orphan cleanup — if the previous admin was deleted via raw SQL (or
        # an earlier reset_admin that pre-dates the cascade), dangling rows
        # in ``user_groups`` can survive and collide with a freshly-inserted
        # admin that reuses the old primary key (SQLite reuses IDs on
        # INTEGER PRIMARY KEY without AUTOINCREMENT). Clear them before the
        # new user → admin-group link is flushed.
        from sqlalchemy import text as _text

        await db.execute(_text("DELETE FROM user_groups WHERE user_id NOT IN (SELECT id FROM users)"))

        # Ensure the "Administrators" system group exists. It is normally seeded
        # by migration m001, but a rescue path (CLI reset_admin + fresh DB) may
        # reach setup before seeds run, so we create it on demand.
        admin_group_result = await db.execute(select(Group).where(Group.name == "Administrators"))
        admin_group = admin_group_result.scalar_one_or_none()
        if admin_group is None:
            admin_group_def = DEFAULT_GROUPS["Administrators"]
            admin_group = Group(
                name="Administrators",
                description=admin_group_def["description"],
                permissions=list(admin_group_def["permissions"]),
                is_system=admin_group_def["is_system"],
            )
            db.add(admin_group)
            await db.flush()
            logger.info("Seeded missing 'Administrators' system group during setup")

        admin_user = User(
            username=request.admin_username.strip(),
            email=request.admin_email.strip() if request.admin_email else None,
            password_hash=replacement_hash,
            role="admin",
            is_active=True,
        )
        admin_user.groups.append(admin_group)
        db.add(admin_user)

        # Mark setup as completed for UI fast-path. The authoritative check is
        # still has_any_admin(), so this flag is advisory only.
        await set_setup_completed(db, True)
        await db.commit()
        await db.refresh(admin_user)

        # Invalidate the setup-gate cache so subsequent requests are unblocked
        # without a restart.
        try:
            from backend.app.main import invalidate_setup_gate_cache  # local import to avoid cycle

            invalidate_setup_gate_cache()
        except Exception:
            # main.py cache is nice-to-have; tolerate its absence (e.g. during
            # test imports).
            pass

        # Reload with groups populated for the response.
        result = await db.execute(select(User).where(User.id == admin_user.id).options(selectinload(User.groups)))
        admin_user = result.scalar_one()

        issued = await stage_session(
            db,
            VerifiedOutcome(capture_account(admin_user), "local"),
            remember_me=False,
            remote=arrived_remote(),
            issue_refresh=False,
        )
        await db.commit()
        access_token = issued.access_token

        logger.info("Initial admin user created during setup: %s", admin_user.username)

        return SetupResponse(
            admin_created=True,
            access_token=access_token,
            token_type="bearer",
            user=_user_to_response(admin_user),
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Setup error: %s", e, exc_info=True)
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Setup failed",
        )


@router.get("/status")
async def get_auth_status(db: AsyncSession = Depends(get_auth_db)):
    """Get authentication status (public endpoint).

    ``requires_setup`` is ``True`` iff no active admin user exists. Auth itself
    is always on - the legacy ``auth_enabled`` field is kept as ``True`` for
    backward compatibility with older frontends.

    From afar it also says so, and which files this farm's page is made of: a page left open over an update of the
    farm finds other names there and loads itself anew.
    """
    answer = {"auth_enabled": True, "requires_setup": not await has_any_admin(db)}
    if arrived_remote():
        answer |= {"remote": True, "page_entry": (await own_page()).entry}
    return answer


@router.post("/login", response_model=LoginResponse)
async def login(
    request: LoginRequest,
    raw_request: Request,
    response: Response,
    db: AsyncSession = Depends(get_auth_db),
):
    """Login and get access token.

    Supports username or email-based login. Username lookup is case-insensitive.

    §18.5 rate limiting: two sliding-window buckets — per-username
    (MAX_LOGIN_ATTEMPTS_PER_USERNAME in 15 min) and per-client-IP
    (MAX_LOGIN_ATTEMPTS_PER_IP in 15 min). On successful login both buckets
    are cleared. Behind a reverse proxy configure ``TRUSTED_PROXY_IPS`` so
    the real client IP is used; otherwise the TCP peer is.
    """
    from backend.app.core.rate_limit import (
        MAX_LOGIN_ATTEMPTS_PER_IP,
        MAX_LOGIN_ATTEMPTS_PER_USERNAME,
        check_rate_limit,
        clear_failed_attempts,
        record_failed_attempt,
    )
    from backend.app.models.auth_ephemeral import EventType

    client_ip = _get_client_ip(raw_request)
    await check_rate_limit(
        db, request.username, event_type=EventType.LOGIN_ATTEMPT, max_attempts=MAX_LOGIN_ATTEMPTS_PER_USERNAME
    )
    await check_rate_limit(db, client_ip, event_type=EventType.LOGIN_IP, max_attempts=MAX_LOGIN_ATTEMPTS_PER_IP)

    # #1589: initialize `user` up front so every downstream branch can read it
    # without UnboundLocalError. The local-credentials path below is now
    # skippable (gated by local_login_allowed), so the init can no longer rely
    # on that path running unconditionally.
    user = None
    # Check if LDAP is enabled
    ldap_user = None
    ldap_settings = await _get_ldap_settings(db)
    known_ldap_user = await get_user_by_username(db, request.username) if ldap_settings else None
    known_ldap_capture = capture_account(known_ldap_user) if known_ldap_user is not None else None
    if known_ldap_user is not None:
        db.expunge(known_ldap_user)
    await db.rollback()
    if ldap_settings:
        try:
            from backend.app.services.ldap_service import (
                LDAPGroupLookupError,
                LDAPReferralError,
                authenticate_ldap_user,
                parse_ldap_config,
            )

            ldap_config = parse_ldap_config(ldap_settings)
            if ldap_config:
                ldap_user = await asyncio.shield(
                    auth_runtime.spawn(
                        asyncio.to_thread(authenticate_ldap_user, ldap_config, request.username, request.password)
                    )
                )
        except LDAPGroupLookupError:
            raise HTTPException(
                status_code=503, detail="LDAP group lookup incomplete", headers={"Retry-After": "5"}
            ) from None
        except LDAPReferralError:
            raise HTTPException(
                status_code=503, detail="LDAP directory search failed", headers={"Retry-After": "5"}
            ) from None
        except Exception:
            import logging

            logging.getLogger(__name__).warning("LDAP authentication unavailable, falling back to local")
            ldap_user = None

        # Local persistence is outside the directory fallback. Infrastructure
        # failures are 503 at the auth DB boundary; programming errors stay 500.
        if ldap_user:
            newly_provisioned = False
            user = await get_user_by_username(db, ldap_user.username)
            if user is not None and known_ldap_capture is None:
                # A directory alias can reveal the canonical existing account
                # only after the first lookup/bind. Capture that incarnation,
                # then verify again outside SQL; never bless a generation read
                # after an already-completed external proof.
                known_ldap_capture = capture_account(user)
                db.expunge(user)
                await db.rollback()
                try:
                    repeated = await asyncio.shield(
                        auth_runtime.spawn(
                            asyncio.to_thread(authenticate_ldap_user, ldap_config, request.username, request.password)
                        )
                    )
                except LDAPGroupLookupError:
                    raise HTTPException(503, "LDAP group lookup incomplete", headers={"Retry-After": "5"}) from None
                except LDAPReferralError:
                    raise HTTPException(503, "LDAP directory search failed", headers={"Retry-After": "5"}) from None
                if repeated is None or repeated.username.casefold() != ldap_user.username.casefold():
                    raise refused()
                ldap_user = repeated
                user = await get_user_by_username(db, ldap_user.username)
                if user is None:
                    raise refused()
            if user is not None and known_ldap_capture is not None:
                if user.account_identity != known_ldap_capture.account_identity:
                    raise refused()
                await guard_accounts(db, [known_ldap_capture])
            if user and user.auth_source != "ldap":
                user = None
                ldap_user = None
            elif not user:
                if not ldap_config.auto_provision:
                    ldap_user = None
                else:
                    user = await _provision_ldap_user(db, ldap_user, ldap_config)
                    newly_provisioned = True
            if user and ldap_user and not newly_provisioned:
                await _sync_ldap_user(db, user, ldap_user, ldap_config)

    if user is not None and ldap_user is not None:
        initial = known_ldap_capture or capture_account(user)
        if user.account_identity != initial.account_identity:
            raise refused()
        user._verified_outcome = VerifiedOutcome(initial, "ldap")

    # #1589: local username/password gate. LDAP keeps its own switch
    # (ldap_enabled) and is not affected — a delegated directory has its own
    # policy and lockouts and is closer to SSO than to local creds. The env-var
    # BAMDUDE_LOCAL_LOGIN=true bypasses this gate so a server admin can recover
    # an install whose SSO provider is unreachable without editing the DB.
    local_login_allowed = ldap_user is not None or _local_login_env_bypass()
    if not local_login_allowed:
        setting_row = await db.execute(select(Settings).where(Settings.key == "local_login_enabled"))
        row = setting_row.scalar_one_or_none()
        # Default True when the row is absent — matches AppSettings default so
        # fresh installs and tests behave like every release before #1589.
        local_login_allowed = row is None or row.value.lower() == "true"

    # Try username-based authentication (skip if already authenticated via LDAP)
    if not ldap_user and local_login_allowed:
        user = await authenticate_user(db, request.username, request.password)

    # If username auth failed and advanced auth is enabled, try email-based authentication
    if not user and not ldap_user and local_login_allowed:
        advanced_auth = await is_advanced_auth_enabled(db)
        if advanced_auth:
            user = await authenticate_user_by_email(db, request.username, request.password)

    if not user:
        # §18.5: record the failure into both buckets so repeated attempts trip
        # the rate limit even when the username doesn't exist.
        await record_failed_attempt(db, request.username, event_type=EventType.LOGIN_ATTEMPT)
        await record_failed_attempt(db, client_ip, event_type=EventType.LOGIN_IP)
        # #1589: same generic 401 either way — never tell the client whether the
        # username exists or whether local login was disabled. The Settings UI
        # and /auth/advanced-auth/status are the channels for that state;
        # leaking it here would help credential-stuffing distinguish "local
        # disabled" from "wrong password" across an install fleet.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    verified = getattr(user, "_verified_outcome", None)
    if verified is None:
        raise refused()

    # Reload user with groups for proper permission calculation
    result = await db.execute(select(User).where(User.id == user.id).options(selectinload(User.groups)))
    user = result.scalar_one()

    # §18.5: successful login clears both rate-limit buckets for this pair.
    await clear_failed_attempts(db, user.username, event_type=EventType.LOGIN_ATTEMPT)
    await clear_failed_attempts(db, client_ip, event_type=EventType.LOGIN_IP)

    # --- 2FA check ---------------------------------------------------------
    # If the user has any active 2FA method, return a pre_auth_token + cookie
    # instead of a full JWT. The caller completes the flow via
    # ``POST /api/v1/auth/2fa/verify``.
    from backend.app.models.settings import Settings as _Settings
    from backend.app.models.user_totp import UserTOTP

    totp_row = (await db.execute(select(UserTOTP).where(UserTOTP.user_id == user.id))).scalar_one_or_none()
    totp_enabled = totp_row is not None and totp_row.is_enabled

    email_2fa_row = (
        await db.execute(select(_Settings).where(_Settings.key == f"user_{user.id}_email_2fa_enabled"))
    ).scalar_one_or_none()
    email_otp_enabled = email_2fa_row is not None and email_2fa_row.value.lower() == "true" and user.email is not None

    if totp_enabled or email_otp_enabled:
        from backend.app.api.routes.mfa import create_pre_auth_token

        challenge_id = secrets.token_urlsafe(32)
        pre_auth_token = await create_pre_auth_token(db, user.username, challenge_id=challenge_id, verified=verified)
        response.set_cookie(
            key="2fa_challenge",
            value=challenge_id,
            httponly=True,
            secure=raw_request.url.scheme == "https",
            samesite="lax",
            max_age=300,
            path="/api/v1/auth/2fa",
        )
        methods: list[str] = []
        if totp_enabled:
            methods.append("totp")
        if email_otp_enabled:
            methods.append("email")
        if totp_enabled:
            methods.append("backup")
        return LoginResponse(
            requires_2fa=True,
            pre_auth_token=pre_auth_token,
            two_fa_methods=methods,
        )

    # Sliding-session refresh cookie — §18.14. Issued alongside every access
    # token from a password login so the frontend can transparently refresh
    # the short-lived JWT without bouncing the operator through /login
    # every hour. Explicit commit — the test harness's get_db override
    # doesn't auto-commit, so flushing alone would roll back on session close.
    issued = await _issue_refresh_cookie(
        db,
        response,
        raw_request,
        verified=verified,
        remember_me=request.remember_me,
    )
    await db.commit()

    return LoginResponse(
        access_token=issued.access_token,
        token_type="bearer",
        user=_user_to_response(issued.user),
    )


@router.post("/refresh", response_model=LoginResponse)
async def refresh_access_token(request: Request, response: Response, db: AsyncSession = Depends(get_auth_db)):
    from backend.app.core.auth import _hash_refresh_token

    raw = request.cookies.get(REFRESH_TOKEN_COOKIE_NAME)
    if not raw:
        raise HTTPException(401, "No refresh token")
    row = (
        await db.execute(
            select(AuthEphemeralToken).where(
                AuthEphemeralToken.token == _hash_refresh_token(raw), AuthEphemeralToken.token_type == TokenType.REFRESH
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise refused()
    try:
        captured = capture_ephemeral(row)
    except HTTPException:
        raise refused() from None
    username, family, result = await verify_and_consume_refresh_token(db, raw)
    if result == "race":
        # No response cookie, no family/session revocation, even under two-tab races.
        raise HTTPException(401, "Refresh already rotated by a concurrent request")
    if result == "reuse":
        await db.commit()
        raise HTTPException(401, "Refresh token replay detected; session revoked")
    if result != "ok":
        raise refused()
    principal = await validate_captured(db, captured)
    session = await db.get(AuthSession, captured.sid)
    issued = await _issue_refresh_cookie(
        db,
        response,
        request,
        verified=VerifiedOutcome(capture_account(principal.user), session.auth_source),
        remember_me=session.remember_me,
        family_id=family,
    )
    await db.commit()
    return LoginResponse(access_token=issued.access_token, token_type="bearer", user=_user_to_response(issued.user))


@router.get("/me", response_model=UserResponse)
async def get_current_user_info(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    db: AsyncSession = Depends(get_auth_db),
    request: Request = None,
):
    """Get current user information.

    Accepts JWT tokens (via Authorization: Bearer header) and API keys
    (via X-API-Key header or Authorization: Bearer bd_xxx). API keys report
    their owner's identity and the permissions the key can actually exercise —
    see ``_api_key_to_user_response``.
    """
    # Check for API key via X-API-Key header
    if x_api_key:
        api_key = await _validate_api_key(db, x_api_key, request)
        if api_key:
            return await _api_key_to_user_response(db, api_key)

    # Check for Bearer token (could be JWT or API key)
    if credentials is not None:
        token = credentials.credentials
        # Check if it's an API key (bd_, or Bambuddy-era bb_)
        if is_api_key_token(token):
            api_key = await _validate_api_key(db, token, request)
            if api_key:
                return await _api_key_to_user_response(db, api_key)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid API key",
                headers={"WWW-Authenticate": "Bearer"},
            )

        try:
            authority = await resolve_jwt_authority(request, token)
        except JWTValidationFailure as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Could not validate credentials",
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc
        answer = _user_to_response(authority.user)
        if arrived_remote():
            answer.remote = RemoteView(
                groups=dict(rules.current.in_force().states),
                until=rules.current.term and rules.current.term.until,
                seconds_left=rules.current.seconds_left(),
                may_close=authority.user.holds(Permission.CLOUD_LINK_MANAGE),
            )
        return answer

    # No credentials provided
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: AsyncSession = Depends(get_auth_db),
):
    from backend.app.core.auth import _hash_refresh_token

    capture = None
    if authorization and authorization.startswith("Bearer "):
        try:
            payload = jwt.decode(authorization[7:], SECRET_KEY, algorithms=[ALGORITHM], options={"verify_exp": False})
            if (
                isinstance(payload.get("uid"), str)
                and isinstance(payload.get("gen"), int)
                and isinstance(payload.get("sid"), str)
            ):
                capture = FrozenAuthority("session", payload["uid"], 0, payload["gen"], payload["sid"])
        except JWTError:
            pass
    if capture is None:
        raw = request.cookies.get(REFRESH_TOKEN_COOKIE_NAME)
        row = (
            (
                await db.execute(
                    select(AuthEphemeralToken).where(
                        AuthEphemeralToken.token == _hash_refresh_token(raw),
                        AuthEphemeralToken.token_type == TokenType.REFRESH,
                    )
                )
            ).scalar_one_or_none()
            if raw
            else None
        )
        if row is not None:
            capture = capture_ephemeral(row)
    if capture is not None:
        try:
            await stage_revoke_session(db, capture)
            await db.commit()
        except HTTPException as exc:
            if exc.status_code != 401:
                raise
            await db.rollback()
    _clear_refresh_cookie(response, request)
    return {"message": "Logged out successfully"}


@router.post("/ws-token")
async def create_ws_token(request: Request, user: User | None = RequirePermission(Permission.WEBSOCKET_CONNECT)):
    """Mint a short-lived token for the ``/api/v1/ws`` WebSocket connection.

    The HTTP auth middleware never sees the WebSocket upgrade (it only runs on
    the "http" scope), and browsers can't attach an Authorization header to a
    WebSocket, so the SPA obtains a token here and passes it as ``?token=``.
    Gated by ``WEBSOCKET_CONNECT`` so only an authenticated principal (or an
    API key with ``can_read_status``) can subscribe to the event fan-out.

    The minting user is recorded on the token so the connection can be tagged for
    per-user broadcasts; ``user`` is None for API-key callers (global-only).
    """
    from backend.app.core.auth import capture_request_authority

    return {"token": await create_websocket_token(authority=await capture_request_authority(request))}


@router.post("/media-token")
async def mint_media_token(current_user: User = Depends(get_current_active_user)):
    """Mint a short-lived token for the ``<img>`` / ``<video>`` media routes (audit D9 a2).

    Thumbnails, plate previews, timelapses and covers are loaded as element
    ``src`` URLs, which cannot carry an ``Authorization`` header. Any signed-in
    user may ask: what the token reaches is decided per request by the
    permission and ownership rules of the resource it names. It records the
    user, so ownership can be checked; it opens no camera route.

    JWT only. An API key has no user to record, and needs no token — the media
    routes read ``X-API-Key`` / ``Bearer bd_…`` directly, under its scopes.
    """
    return {"token": await create_media_token(authority=current_user._auth_capture)}


# Advanced Authentication Endpoints


async def _resolve_smtp_draft(db: AsyncSession, draft: SMTPSettingsUpdate | None) -> SMTPSettings | None:
    from backend.app.core.credential_config import lock_credential_config, merge_secret_fields

    await lock_credential_config(db)
    stored_model = await get_smtp_settings(db)
    if draft is None:
        return stored_model
    stored = stored_model.model_dump() if stored_model else {}
    changes = draft.model_dump(exclude_unset=True)
    actions = changes.pop("secret_actions", None)
    # Honor the old TLS selector only when the new selector is absent.
    if "smtp_use_tls" in changes and "smtp_security" not in changes:
        changes["smtp_security"] = "starttls" if changes["smtp_use_tls"] else "ssl"

    def scope(c):
        # Auth-off never transmits the retained password. Its destination and
        # account remain bound, including while disabled, for safe re-enabling.
        return (
            str(c.get("smtp_host") or "").strip().lower(),
            c.get("smtp_port", 587),
            c.get("smtp_security", "starttls"),
            c.get("smtp_username") or "",
        )

    merged = merge_secret_fields(
        stored,
        changes,
        {"smtp_password"},
        actions,
        creating=stored_model is None,
        legacy_blank_keep={"smtp_password"},
        scope=scope,
    )
    resolved = SMTPSettings(**merged)
    if not resolved.smtp_host.strip() or not resolved.smtp_from_email.strip():
        raise HTTPException(422, "SMTP host and sender are required")
    if resolved.smtp_security not in {"none", "ssl", "starttls"} or not 1 <= resolved.smtp_port <= 65535:
        raise HTTPException(422, "Invalid SMTP transport")
    if resolved.smtp_auth_enabled and (not resolved.smtp_username or not resolved.smtp_password):
        raise HTTPException(400, "Authenticated SMTP requires a username and password")
    return resolved


@router.post("/smtp/test", response_model=TestSMTPResponse, dependencies=[RequireAdmin()])
async def test_smtp_connection(
    test_request: TestSMTPRequest,
    current_user: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
    db: AsyncSession = Depends(get_auth_db),
):
    """Test SMTP connection using saved settings (admin only when auth enabled)."""
    import logging

    logger = logging.getLogger(__name__)

    smtp_settings = await _resolve_smtp_draft(db, test_request.settings)
    await db.rollback()  # Draft tests never persist or hold locks across I/O.
    try:
        if not smtp_settings:
            return TestSMTPResponse(success=False, message="SMTP settings not configured. Save SMTP settings first.")

        # Send test email
        send_email(
            smtp_settings=smtp_settings,
            to_email=test_request.test_recipient,
            subject="BamDude SMTP Test",
            body_text="This is a test email from BamDude. If you received this, your SMTP settings are working correctly!",
            body_html="<p>This is a test email from <strong>BamDude</strong>.</p><p>If you received this, your SMTP settings are working correctly!</p>",
        )

        logger.info(f"Test email sent successfully to {test_request.test_recipient}")
        return TestSMTPResponse(success=True, message="Test email sent successfully")
    except Exception:
        logger.error("Failed to send test email")
        # Driver exceptions can contain credentials; keep the UI response generic.
        return TestSMTPResponse(success=False, message="Failed to send test email. Check the server logs.")


@router.get("/smtp", response_model=SMTPSettingsRead | None, dependencies=[RequireAdmin()])
async def get_smtp_config(
    current_user: User | None = RequirePermission(Permission.SETTINGS_READ),
    db: AsyncSession = Depends(get_auth_db),
):
    """Get SMTP settings (admin only when auth enabled). Password is not returned."""
    smtp_settings = await get_smtp_settings(db)
    return (
        SMTPSettingsRead(**smtp_settings.model_dump(), smtp_password_configured=bool(smtp_settings.smtp_password))
        if smtp_settings
        else None
    )


@router.post("/smtp", response_model=dict, dependencies=[RequireAdmin()])
async def save_smtp_config(
    smtp_settings: SMTPSettingsUpdate,
    current_user: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
    db: AsyncSession = Depends(get_auth_db),
):
    """Save SMTP settings (admin only when auth enabled)."""
    import logging

    logger = logging.getLogger(__name__)

    resolved = await _resolve_smtp_draft(db, smtp_settings)
    try:
        await save_smtp_settings(db, resolved)
        await db.commit()
        logger.info(f"SMTP settings updated by admin user: {current_user.username if current_user else 'anonymous'}")
        return {"message": "SMTP settings saved successfully"}
    except Exception:
        await db.rollback()
        logger.error("Failed to save SMTP settings")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save SMTP settings",
        )


@router.post("/advanced-auth/enable", response_model=dict)
async def enable_advanced_auth(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_auth_db),
):
    """Enable advanced authentication (admin only).

    Requires SMTP settings to be configured and tested first.
    """
    import logging

    logger = logging.getLogger(__name__)

    # Reload user with groups for proper is_admin check
    result = await db.execute(select(User).where(User.id == current_user.id).options(selectinload(User.groups)))
    user = result.scalar_one()

    if not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can enable advanced authentication",
        )

    # Verify SMTP settings are configured
    smtp_settings = await get_smtp_settings(db)
    if not smtp_settings:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="SMTP settings must be configured before enabling advanced authentication",
        )

    try:
        await set_advanced_auth_enabled(db, True)
        await db.commit()
        logger.info(f"Advanced authentication enabled by admin user: {user.username}")
        return {"message": "Advanced authentication enabled successfully", "advanced_auth_enabled": True}
    except Exception as e:
        await db.rollback()
        logger.error("Failed to enable advanced authentication: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to enable advanced authentication",
        )


@router.post("/advanced-auth/disable", response_model=dict)
async def disable_advanced_auth(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_auth_db),
):
    """Disable advanced authentication (admin only)."""
    import logging

    logger = logging.getLogger(__name__)

    # Reload user with groups for proper is_admin check
    result = await db.execute(select(User).where(User.id == current_user.id).options(selectinload(User.groups)))
    user = result.scalar_one()

    if not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can disable advanced authentication",
        )

    try:
        await set_advanced_auth_enabled(db, False)
        await db.commit()
        logger.info(f"Advanced authentication disabled by admin user: {user.username}")
        return {"message": "Advanced authentication disabled successfully", "advanced_auth_enabled": False}
    except Exception as e:
        await db.rollback()
        logger.error("Failed to disable advanced authentication: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to disable advanced authentication",
        )


@router.get("/advanced-auth/status")
async def get_advanced_auth_status(db: AsyncSession = Depends(get_auth_db)):
    """Get advanced authentication status.

    Surfaces ``local_login_enabled`` and ``autologin_provider_id`` (#1589) so
    the LoginPage can decide whether to render the credentials form and whether
    to redirect unauthenticated visitors directly to an SSO provider, in a
    single query. ``BAMDUDE_LOCAL_LOGIN=true`` flips the reported
    ``local_login_enabled`` back to True so the recovery path is visible.
    """
    from backend.app.models.oidc_provider import OIDCProvider  # inline: not module-level in auth.py

    advanced_auth_enabled = await is_advanced_auth_enabled(db)
    smtp_configured = await get_smtp_settings(db) is not None

    setting_row = await db.execute(select(Settings).where(Settings.key == "local_login_enabled"))
    row = setting_row.scalar_one_or_none()
    db_local_enabled = row is None or row.value.lower() == "true"
    local_login_enabled = db_local_enabled or _local_login_env_bypass()

    # Autologin provider must be both flagged AND enabled — disabling a provider
    # should not silently keep redirecting visitors to it.
    autologin = await db.execute(
        select(OIDCProvider.id, OIDCProvider.autologin_remember)
        .where(OIDCProvider.is_autologin.is_(True), OIDCProvider.is_enabled.is_(True))
        .limit(1)
    )
    autologin_provider_id, autologin_remember = autologin.first() or (None, False)

    return {
        "advanced_auth_enabled": advanced_auth_enabled,
        "smtp_configured": smtp_configured,
        # From afar it is refused, so it is not offered.
        "password_reset_available": not arrived_remote()
        and is_password_reset_available(smtp_configured=smtp_configured, local_login_enabled=local_login_enabled),
        "local_login_enabled": local_login_enabled,
        "autologin_provider_id": autologin_provider_id,
        # Whether the login page asks to keep an autologin sign-in past the tab (upstream #4082).
        "autologin_remember": autologin_remember,
    }


@router.post("/forgot-password", response_model=ForgotPasswordResponse)
async def forgot_password(
    request: ForgotPasswordRequest,
    raw_request: Request,
    db: AsyncSession = Depends(get_auth_db),
):
    """Request password reset via email (advanced auth only).

    §18.5 rate limiting: 3/15 min per email address + 10/15 min per client IP.
    Buckets recorded on every call (not just failures) because the endpoint is
    public and intentionally returns success even for nonexistent emails
    (anti-enumeration) — a per-email counter without this would let an
    attacker mass-trigger sends as long as each email is unique.
    """
    import logging

    from backend.app.core.rate_limit import (
        MAX_PASSWORD_RESET_PER_IP,
        MAX_PASSWORD_RESET_PER_USERNAME,
        check_rate_limit,
        record_failed_attempt,
    )
    from backend.app.models.auth_ephemeral import EventType

    logger = logging.getLogger(__name__)

    client_ip = _get_client_ip(raw_request)
    await check_rate_limit(
        db, request.email, event_type=EventType.PASSWORD_RESET_SEND, max_attempts=MAX_PASSWORD_RESET_PER_USERNAME
    )
    await check_rate_limit(
        db, client_ip, event_type=EventType.PASSWORD_RESET_IP, max_attempts=MAX_PASSWORD_RESET_PER_IP
    )
    # Record the event eagerly — see docstring for the anti-enumeration rationale.
    await record_failed_attempt(db, request.email, event_type=EventType.PASSWORD_RESET_SEND)
    await record_failed_attempt(db, client_ip, event_type=EventType.PASSWORD_RESET_IP)

    # #1589: forgot-password is a local-credentials flow — useless when local
    # login is disabled (the reset wouldn't grant access anyway). Same gate as
    # /auth/login, with the same env-var bypass for SSO-broken recovery.
    if not _local_login_env_bypass():
        setting_row = await db.execute(select(Settings).where(Settings.key == "local_login_enabled"))
        row = setting_row.scalar_one_or_none()
        if row is not None and row.value.lower() != "true":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Local login is disabled – use SSO instead.",
            )

    # Recovery needs a way to send mail, and nothing else. It is NOT gated on
    # ``advanced_auth_enabled`` — see ``is_password_reset_available``.
    smtp_settings = await get_smtp_settings(db)
    if not smtp_settings:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Email service is not configured",
        )

    # Find user by email
    user = await get_user_by_email(db, request.email)

    # Always return success message to prevent email enumeration
    # but only send email if user exists and is not an LDAP user
    if user and user.is_active and user.auth_source != "ldap":
        try:
            # ⚠️ The password is NOT touched here. The old flow generated one,
            # stored it and mailed it in the clear, which meant knowing an
            # address was enough to rotate that account's password — the owner
            # was locked out by a request they never made and never saw. The
            # account changes only when somebody proves they read the message,
            # by spending the token below.
            raw_token = await create_password_reset_token(db, user.username)
            login_url = await get_external_login_url(db)
            # The fragment is never sent to the server, so the token stays out
            # of access logs, proxies and Referer headers; LoginPage picks it up
            # client-side and clears it from the URL.
            reset_url = f"{login_url}#reset_token={raw_token}"

            subject, text_body, html_body = await create_password_reset_link_email_from_template(
                db,
                user.username,
                reset_url,
                int(PASSWORD_RESET_TOKEN_TTL.total_seconds() // 3600),
            )
            recipient, username = user.email, user.username
            await db.rollback()
            await asyncio.shield(
                auth_runtime.spawn(
                    asyncio.to_thread(send_email, smtp_settings, recipient, subject, text_body, html_body)
                )
            )
            logger.info("Password reset link sent to user %s", username)
        except Exception as e:
            logger.error("Failed to send password reset email: %s", e)
            # Don't reveal error to user for security

    return ForgotPasswordResponse(
        message="If the email address is associated with an account, a password reset email has been sent."
    )


@router.post("/forgot-password/confirm", response_model=ForgotPasswordResponse)
async def forgot_password_confirm(
    request: ForgotPasswordConfirmRequest,
    raw_request: Request,
    db: AsyncSession = Depends(get_auth_db),
):
    """Spend a reset token from the e-mail link and set the new password.

    Rate-limited per client IP on the same bucket as the send half. Guessing a
    32-byte urlsafe token is not a realistic attack, but an endpoint that
    changes passwords and needs no credentials should not be free to hammer.

    The refusal is deliberately specific ("invalid or expired") — unlike the
    send half it leaks nothing: the caller already holds a token or does not.
    """
    import logging

    from backend.app.core.rate_limit import (
        MAX_PASSWORD_RESET_PER_IP,
        check_rate_limit,
        record_failed_attempt,
    )
    from backend.app.models.auth_ephemeral import EventType

    logger = logging.getLogger(__name__)

    client_ip = _get_client_ip(raw_request)
    await check_rate_limit(
        db, client_ip, event_type=EventType.PASSWORD_RESET_IP, max_attempts=MAX_PASSWORD_RESET_PER_IP
    )
    await record_failed_attempt(db, client_ip, event_type=EventType.PASSWORD_RESET_IP)

    await db.rollback()
    replacement_hash = await hash_password_async(request.new_password)
    username = await consume_password_reset_token(db, request.token)
    if username is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This password reset link is invalid or has expired.",
        )

    user = await get_user_by_username(db, username)
    # The token outlived its account, or the account was suspended or moved to
    # LDAP since the mail went out. Same refusal — the link is simply no good.
    if user is None or not user.is_active or user.auth_source == "ldap":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This password reset link is invalid or has expired.",
        )

    await stage_end_sessions(db, capture_account(user), "forgotten_password_reset")
    user.password_hash = replacement_hash
    user.password_changed_at = utcnow()
    await db.commit()

    logger.info("Password reset completed for user %s", user.username)
    return ForgotPasswordResponse(message="Your password has been changed. You can sign in with it now.")


@router.post("/reset-password", response_model=ResetPasswordResponse)
async def reset_user_password(
    request: ResetPasswordRequest,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_auth_db),
):
    """Reset a user's password and send them an email (admin only, advanced auth only)."""
    import logging

    logger = logging.getLogger(__name__)

    # Reload user with groups for proper is_admin check
    result = await db.execute(select(User).where(User.id == current_user.id).options(selectinload(User.groups)))
    admin_user = result.scalar_one()

    if not admin_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can reset user passwords",
        )

    # Check if advanced auth is enabled
    advanced_auth = await is_advanced_auth_enabled(db)
    if not advanced_auth:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Advanced authentication is not enabled",
        )

    # Get SMTP settings
    smtp_settings = await get_smtp_settings(db)
    if not smtp_settings:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Email service is not configured",
        )

    # Find user to reset
    result = await db.execute(select(User).where(User.id == request.user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    if user.auth_source == "ldap":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot reset password for LDAP users - passwords are managed by the LDAP server",
        )

    if not user.email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User does not have an email address configured",
        )

    try:
        # Generate new password
        new_password = generate_secure_password()
        target_capture = capture_account(user)
        await db.rollback()
        replacement_hash = await hash_password_async(new_password)
        proof = await guard_accounts(db, [current_user._auth_capture, target_capture], require_active=False)
        actor = await validate_captured(db, current_user._auth_capture, proof=proof)
        if not actor.user.is_admin:
            raise HTTPException(403, "Only admins can reset user passwords")
        user = (
            await db.execute(select(User).where(User.account_identity == target_capture.account_identity))
        ).scalar_one()
        await stage_end_sessions(db, target_capture, "admin_password_reset")
        user.password_hash = replacement_hash
        user.password_changed_at = utcnow()  # The durable epoch, not this display timestamp, revokes credentials.
        # §18.14: kill all the user's sliding-session refresh tokens too (same
        # reasoning as the forgot-password branch above).
        await db.commit()

        login_url = await get_external_login_url(db)

        # Send password reset email
        subject, text_body, html_body = await create_password_reset_email_from_template(
            db, user.username, new_password, login_url
        )
        recipient, username, actor_name = user.email, user.username, admin_user.username
        await db.rollback()
        await asyncio.shield(
            auth_runtime.spawn(asyncio.to_thread(send_email, smtp_settings, recipient, subject, text_body, html_body))
        )
        logger.info("Password reset by admin %s for user %s", actor_name, username)
        return ResetPasswordResponse(message=f"Password reset email sent to {recipient}")
    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error("Failed to reset password (%s)", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to reset password",
        )


# LDAP Authentication Helpers


async def _get_ldap_settings(db: AsyncSession) -> dict[str, str] | None:
    """Get LDAP settings from the database. Returns None if LDAP is not enabled."""
    ldap_keys = [
        "ldap_enabled",
        "ldap_server_url",
        "ldap_bind_dn",
        "ldap_bind_password",
        "ldap_search_base",
        "ldap_user_filter",
        "ldap_security",
        "ldap_group_mapping",
        "ldap_auto_provision",
        "ldap_ca_cert_path",
        "ldap_default_group",
    ]
    result = await db.execute(select(Settings).where(Settings.key.in_(ldap_keys)))
    settings = {s.key: s.value for s in result.scalars().all()}
    if settings.get("ldap_enabled", "false").lower() != "true":
        return None
    return settings


async def _provision_ldap_user(db: AsyncSession, ldap_user, ldap_config) -> User:
    """Create a new local user from LDAP authentication."""
    import logging

    from backend.app.services.ldap_service import resolve_group_mapping

    logger = logging.getLogger(__name__)

    if getattr(ldap_user, "groups_complete", True) is False:
        raise HTTPException(503, "LDAP group lookup incomplete")

    new_user = User(
        username=ldap_user.username,
        email=ldap_user.email,
        password_hash=None,
        role="user",
        auth_source="ldap",
        is_active=True,
        groups=[],
    )

    # Map LDAP groups to BamDude groups, falling back to the configured default group
    # when the user is authenticated but has no matching group mapping.
    mapped_group_names = resolve_group_mapping(ldap_user.groups, ldap_config.group_mapping)
    if not mapped_group_names and ldap_config.default_group:
        mapped_group_names = [ldap_config.default_group]
        logger.warning(
            "LDAP user %s has no mapped groups - assigning configured default group '%s'",
            ldap_user.username,
            ldap_config.default_group,
        )
    if mapped_group_names:
        groups_result = await db.execute(select(Group).where(Group.name.in_(mapped_group_names)))
        new_user.groups = list(groups_result.scalars().all())

    db.add(new_user)
    await db.flush()
    logger.info("Auto-provisioned LDAP user: %s (groups: %s)", new_user.username, mapped_group_names)
    return new_user


async def _sync_ldap_user(db: AsyncSession, user: User, ldap_user, ldap_config) -> None:
    """Sync LDAP user attributes (email, groups) on each login.

    Group sync only touches BamDude groups that LDAP is configured to
    manage — that is, the values of ``group_mapping`` plus
    ``default_group``. Any group outside that set is assumed to be a
    manual admin assignment and is preserved across logins (upstream
    Bambuddy #1292 / commit 5fea138f). Manual assignments to a BamDude
    group that IS LDAP-managed are still overridden by LDAP truth,
    because revoking access in LDAP must propagate to BamDude on next
    login.
    """
    import logging

    from backend.app.services.ldap_service import resolve_group_mapping

    logger = logging.getLogger(__name__)

    if getattr(ldap_user, "groups_complete", True) is False:
        raise HTTPException(503, "LDAP group lookup incomplete")

    changed = False

    # Update email if changed
    if ldap_user.email and ldap_user.email != user.email:
        user.email = ldap_user.email
        changed = True

    # Compute the set of BamDude groups LDAP is allowed to manage. Anything
    # outside this set is left alone so manual admin assignments survive
    # logins (#1292).
    ldap_managed_names: set[str] = set(ldap_config.group_mapping.values())
    if ldap_config.default_group:
        ldap_managed_names.add(ldap_config.default_group)

    # Resolve what LDAP says the user should currently be in. Fall back to
    # the configured default group when the user has no mapped groups so
    # authenticated LDAP users are never left permission-less.
    mapped_group_names = resolve_group_mapping(ldap_user.groups, ldap_config.group_mapping)
    if not mapped_group_names and ldap_config.default_group:
        mapped_group_names = [ldap_config.default_group]
        logger.warning(
            "LDAP user %s has no mapped groups - assigning configured default group '%s'",
            user.username,
            ldap_config.default_group,
        )

    if mapped_group_names:
        groups_result = await db.execute(select(Group).where(Group.name.in_(mapped_group_names)))
        new_ldap_groups = list(groups_result.scalars().all())
    else:
        new_ldap_groups = []

    # Preserve manual assignments to non-LDAP-managed groups; replace only
    # the LDAP-managed slice with the resolved set. Edge case: a manual
    # assignment to a group that IS in the LDAP mapping is still overridden
    # by LDAP state — once an assignment is in the user_groups table you
    # can't tell manual-but-mapped from LDAP-derived, so LDAP wins for any
    # group it has authority over.
    preserved_manual_groups = [g for g in user.groups if g.name not in ldap_managed_names]
    new_groups = preserved_manual_groups + new_ldap_groups

    current_group_ids = {g.id for g in user.groups}
    new_group_ids = {g.id for g in new_groups}
    if current_group_ids != new_group_ids:
        had_admin_group = any(g.name == ADMIN_GROUP_NAME for g in user.groups)
        keeps_admin_group = any(g.name == ADMIN_GROUP_NAME for g in new_groups)
        if had_admin_group and not keeps_admin_group:
            if user.is_active:
                await require_other_active_admin(db, user.id, LAST_ADMIN_DEMOTION)
            user.role = "user"
        user.groups = new_groups
        changed = True

    if changed:
        await db.commit()
        logger.info("Synced LDAP user attributes: %s", user.username)


@router.post("/ldap/test", dependencies=[RequireAdmin()])
async def test_ldap(
    draft: Annotated[AppSettingsUpdate | None, Body()] = None,
    current_user: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
    db: AsyncSession = Depends(get_auth_db),
):
    """Test LDAP connection using saved settings (admin only when auth enabled)."""
    import logging

    from backend.app.services.ldap_service import LDAP_ERROR_MESSAGES, parse_ldap_config, test_ldap_connection

    logger = logging.getLogger(__name__)

    from backend.app.api.routes.settings import _validate_ldap_destination, get_setting, resolve_settings_credentials
    from backend.app.core.credential_config import lock_credential_config

    changes = draft.model_dump(exclude_unset=True) if draft else {}
    actions = changes.pop("secret_actions", None)
    if any(not key.startswith("ldap_") for key in changes) or any(
        key not in {"ldap_bind_password", "ldap_server_url"} for key in actions or {}
    ):
        raise HTTPException(422, "Only LDAP settings are accepted")
    await lock_credential_config(db)
    merged = await resolve_settings_credentials(db, changes, actions)
    ldap_settings = {
        key: str(value).lower() if isinstance(value, bool) else str(value)
        for key, value in merged.items()
        if key.startswith("ldap_")
    }
    ldap_settings["ldap_enabled"] = "true"
    # Runtime-only restored/operator CA settings are deliberately not draftable.
    # Preserve them so Test verifies exactly as login does.
    ldap_settings["ldap_ca_cert_path"] = await get_setting(db, "ldap_ca_cert_path") or ""
    _validate_ldap_destination(merged)
    await db.rollback()

    config = parse_ldap_config(ldap_settings)
    if not config:
        return {"success": False, "message": "LDAP server URL is not configured"}

    success, message = await asyncio.shield(auth_runtime.spawn(asyncio.to_thread(test_ldap_connection, config)))
    if success:
        logger.info("LDAP connection test successful")
    else:
        logger.warning("LDAP connection test failed")
    return {
        "success": success,
        **(
            {
                "error": next(
                    (code for code, safe in LDAP_ERROR_MESSAGES.items() if safe == message), "connection_failed"
                )
            }
            if not success
            else {}
        ),
        "message": "LDAP connection successful"
        if success
        else message
        if message in LDAP_ERROR_MESSAGES.values()
        else "LDAP connection failed. Verify the server, security mode and bind credentials.",
    }


@router.get("/ldap/status")
async def get_ldap_status(db: AsyncSession = Depends(get_auth_db)):
    """Get LDAP authentication status."""
    # Only fetch the minimum keys needed - never load secrets
    ldap_keys = ["ldap_enabled", "ldap_server_url"]
    result = await db.execute(select(Settings).where(Settings.key.in_(ldap_keys)))
    settings = {s.key: s.value for s in result.scalars().all()}
    return {
        "ldap_enabled": settings.get("ldap_enabled", "false").lower() == "true",
        "ldap_configured": bool(settings.get("ldap_server_url")),
    }


# =============================================================================
# Manual LDAP user provisioning (upstream Bambuddy #1298 / commit d6364646)
# =============================================================================
# Admins can search the directory and provision users directly from the UI
# without enabling auto-provision on login. The two endpoints below pair with
# the new "LDAP" tab in the user-create modal.


@router.get("/ldap/search", response_model=list[LDAPSearchResultResponse], dependencies=[RequireAdmin()])
async def search_ldap_directory(
    q: str,
    current_user: User | None = RequirePermission(Permission.USERS_CREATE),
    db: AsyncSession = Depends(get_auth_db),
):
    """Search the LDAP directory for users matching ``q``.

    Returns up to 25 candidates. The query is matched (case-insensitively,
    with wildcards on both sides) against sAMAccountName, uid, mail,
    displayName, and cn — covering both AD and OpenLDAP layouts. Each
    result is annotated with ``already_provisioned`` so the UI can grey
    out usernames that already exist as BamDude users.

    Requires USERS_CREATE. Minimum query length is 2 characters.
    """
    import logging

    from sqlalchemy import func as sa_func

    from backend.app.services.ldap_service import LDAPOperationError, parse_ldap_config, search_ldap_users

    logger = logging.getLogger(__name__)

    query = q.strip()
    if len(query) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query must be at least 2 characters",
        )

    ldap_settings = await _get_ldap_settings(db)
    if not ldap_settings:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="LDAP is not enabled",
        )

    config = parse_ldap_config(ldap_settings)
    if not config:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="LDAP server URL is not configured",
        )

    captured_actor = current_user._auth_capture
    await db.rollback()
    try:
        results = await asyncio.shield(
            auth_runtime.spawn(asyncio.to_thread(search_ldap_users, config, query, limit=25))
        )
    except LDAPOperationError as exc:
        logger.warning("LDAP directory search failed (%s)", exc.code)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from None
    except Exception:
        logger.warning("LDAP directory search unavailable")
        raise HTTPException(503, "LDAP directory search failed") from None

    proof = await guard_accounts(db, [captured_actor])
    actor = await validate_captured(
        db, captured_actor, required_permissions=(Permission.USERS_CREATE.value,), proof=proof
    )
    if not actor.user.is_admin:
        raise HTTPException(403, "Administrator required")
    if not results:
        return []

    # Annotate ``already_provisioned`` so the SPA can dim / disable rows
    # that map to an existing local row. Case-insensitive lookup mirrors
    # ``create_user``.
    usernames_lower = [r.username.lower() for r in results]
    existing_query = await db.execute(select(User.username).where(sa_func.lower(User.username).in_(usernames_lower)))
    existing_lower = {str(name).lower() for name in existing_query.scalars().all()}

    return [
        LDAPSearchResultResponse(
            username=r.username,
            email=r.email,
            display_name=r.display_name,
            dn=r.dn,
            already_provisioned=r.username.lower() in existing_lower,
        )
        for r in results
    ]


@router.post(
    "/ldap/provision", response_model=UserResponse, status_code=status.HTTP_201_CREATED, dependencies=[RequireAdmin()]
)
async def provision_ldap_user(
    payload: LDAPProvisionRequest,
    current_user: User | None = RequirePermission(Permission.USERS_CREATE),
    db: AsyncSession = Depends(get_auth_db),
):
    """Provision a BamDude user from an existing LDAP directory entry.

    Re-resolves the username via the service-account bind (rather than
    trusting the request body) so group mappings and email come from a
    fresh LDAP read. Applies the same group-mapping / default-group logic
    as the auto-provision login path (``_provision_ldap_user``), so
    behaviour stays identical regardless of whether the user was created
    here or on first login. Requires USERS_CREATE.
    """
    import logging

    from sqlalchemy import func as sa_func

    from backend.app.services.ldap_service import LDAPOperationError, lookup_ldap_user, parse_ldap_config

    logger = logging.getLogger(__name__)

    username = payload.username.strip()
    if not username:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username is required",
        )

    ldap_settings = await _get_ldap_settings(db)
    if not ldap_settings:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="LDAP is not enabled",
        )

    config = parse_ldap_config(ldap_settings)
    if not config:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="LDAP server URL is not configured",
        )

    # Look up via service bind. Service-bind failures bubble up as 503;
    # missing entries surface as 404 to distinguish "directory
    # unreachable" from "username doesn't exist in the directory" in the
    # UI.
    captured_actor = current_user._auth_capture
    await db.rollback()
    try:
        ldap_user = await asyncio.shield(auth_runtime.spawn(asyncio.to_thread(lookup_ldap_user, config, username)))
    except LDAPOperationError as exc:
        logger.warning("LDAP lookup failed during provision (%s)", exc.code)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from None
    except Exception:
        logger.warning("LDAP lookup unavailable during provision")
        raise HTTPException(503, "LDAP directory lookup failed") from None

    if ldap_user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User '{username}' not found in LDAP directory",
        )

    proof = await guard_accounts(db, [captured_actor])
    actor = await validate_captured(
        db, captured_actor, required_permissions=(Permission.USERS_CREATE.value,), proof=proof
    )
    if not actor.user.is_admin:
        raise HTTPException(403, "Administrator required")
    # Reject duplicates — the canonical username from LDAP is what gets
    # stored, so the conflict check uses that rather than the request
    # payload.
    existing = await db.execute(select(User).where(sa_func.lower(User.username) == sa_func.lower(ldap_user.username)))
    # First match, not ``scalar_one_or_none()``: an install can hold two rows
    # differing only by case (the pre-Unicode-fold duplicate check let them in),
    # and refusing is the point here — raising would answer 500 instead of 409.
    existing_user = existing.scalars().first()
    if existing_user is not None:
        if existing_user.auth_source == "ldap":
            detail = f"LDAP user '{ldap_user.username}' is already provisioned"
        else:
            detail = f"A local user with the username '{ldap_user.username}' already exists"
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)

    new_user = await _provision_ldap_user(db, ldap_user, config)

    # Reload with groups eagerly loaded so ``_user_to_response`` can
    # serialise them without lazy-load warnings (matches ``create_user`` /
    # ``list_users`` pattern).
    result = await db.execute(
        select(User).where(User.account_identity == new_user.account_identity).options(selectinload(User.groups))
    )
    new_user = result.scalar_one()
    await db.commit()
    logger.info("Manually provisioned LDAP user %s (id=%d)", new_user.username, new_user.id)
    return _user_to_response(new_user)


# =============================================================================
# Long-lived camera-stream tokens (#1108)
# =============================================================================
# Camera-only V1. Issue scope: a token a user can paste into Home Assistant /
# Frigate / a kiosk and have it keep working for days/weeks rather than
# refreshing the 60-minute ephemeral token. Permission gate: CAMERA_VIEW
# (same blast radius as the existing 60-min token-mint endpoint).


def _long_lived_token_to_response(record, *, plaintext: str | None = None) -> dict:
    """Serialise a LongLivedToken row for the SPA. Plaintext is included
    only at create time (and then never again), per the issue's "shown once"
    contract.
    """
    return {
        "id": record.id,
        "token_identity": record.token_identity,
        "user_id": record.user_id,
        "name": record.name,
        "scope": record.scope,
        "lookup_prefix": record.lookup_prefix,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "expires_at": record.expires_at.isoformat() if record.expires_at else None,
        "last_used_at": record.last_used_at.isoformat() if record.last_used_at else None,
        # Plaintext is the ONLY field the user ever sees in full — copied once
        # to a clipboard / kiosk config and then forgotten.
        "token": plaintext,
        "contract_version": record.contract_version,
        "retired_at": record.retired_at.isoformat() if record.retired_at else None,
        "retired_reason": record.retired_reason,
        "reissue_required": bool(record.retired_at or record.retired_reason),
    }


def _can_manage_long_lived_token(user: User | None, scope: str, action: str) -> bool:
    if user is None:
        return False
    if scope != "monitor":
        return user.has_permission(Permission.CAMERA_VIEW.value)
    permission = {
        "create": Permission.API_KEYS_CREATE,
        "read": Permission.API_KEYS_READ,
        "delete": Permission.API_KEYS_DELETE,
    }[action]
    if not user.has_permission(permission.value):
        return False
    return action != "create" or user.has_all_permissions(Permission.PRINTERS_READ.value, Permission.QUEUE_READ.value)


@router.post("/tokens", response_model=dict, status_code=status.HTTP_201_CREATED)
async def create_long_lived_camera_token(
    payload: dict,
    response: Response,
    current_user: User = RequireAnyPermission(Permission.CAMERA_VIEW, Permission.API_KEYS_CREATE),
    db: AsyncSession = Depends(get_auth_db),
):
    """Mint a long-lived camera-stream token (#1108).

    Body: ``{"name": str, "expires_in_days": int, "scope": "camera_stream"}``.

    The plaintext token is returned **exactly once** in the response. The DB
    only ever stores a pbkdf2 hash, so a leaked DB dump cannot replay the
    token. Hard cap of 365 days; the issue's ``expire_in: 0`` (never) is
    explicitly rejected.

    The answer is the one place the plaintext exists outside the caller, so it
    is marked ``no-store``: no proxy or browser cache keeps a copy (upstream
    #3207).
    """
    import logging as _logging

    from backend.app.services.long_lived_tokens import (
        ALLOWED_SCOPES,
        MAX_TOKEN_LIFETIME_DAYS,
        create_token,
    )

    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(status_code=400, detail="name is required")
    expires_in_days = payload.get("expires_in_days")
    if not isinstance(expires_in_days, int) or expires_in_days <= 0:
        raise HTTPException(
            status_code=400,
            detail=(
                f"expires_in_days must be a positive integer (max {MAX_TOKEN_LIFETIME_DAYS}; #1108: no infinite tokens)"
            ),
        )
    scope = payload.get("scope", "camera_stream")
    if scope not in ALLOWED_SCOPES:
        raise HTTPException(status_code=400, detail=f"unsupported scope: {scope!r}")

    if not _can_manage_long_lived_token(current_user, scope, "create"):
        raise HTTPException(status_code=403, detail="monitor_token_permission_denied")

    try:
        created = await create_token(
            db,
            user_id=current_user.id,
            name=name,
            expires_in_days=expires_in_days,
            scope=scope,
            authority=current_user._auth_capture,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    _logging.getLogger(__name__).info(
        "Long-lived camera token created: user=%s name=%r scope=%s expires=%s",
        current_user.username,
        name,
        scope,
        created.record.expires_at.isoformat(),
    )
    response.headers["Cache-Control"] = "no-store"
    return _long_lived_token_to_response(created.record, plaintext=created.plaintext)


@router.get("/tokens", response_model=list[dict])
async def list_long_lived_tokens(
    user_id: int | None = None,
    current_user: User = RequireAnyPermission(Permission.CAMERA_VIEW, Permission.API_KEYS_READ),
    db: AsyncSession = Depends(get_auth_db),
):
    """List long-lived tokens.

    Default: caller's own tokens.
    Admins can pass ``?user_id=N`` to see another user's tokens, or omit it
    to see everything (handy for leak triage).
    """
    from backend.app.services.long_lived_tokens import list_user_tokens

    if current_user is None:
        raise HTTPException(status_code=403, detail="User session required")

    proof = await guard_accounts(db, [current_user._auth_capture])
    principal = await validate_captured(db, current_user._auth_capture, proof=proof)
    current_user = user_with_groups = principal.user

    if user_id is None or user_id == current_user.id:
        records = await list_user_tokens(db, current_user.id)
    elif user_with_groups.is_admin:
        records = await list_user_tokens(db, user_id)
    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can list other users' tokens",
        )
    return [
        _long_lived_token_to_response(r) for r in records if _can_manage_long_lived_token(current_user, r.scope, "read")
    ]


@router.get("/tokens/all", response_model=list[dict])
async def list_all_long_lived_tokens(
    current_user: User = RequireAnyPermission(Permission.CAMERA_VIEW, Permission.API_KEYS_READ),
    db: AsyncSession = Depends(get_auth_db),
):
    """Admin-only: every active long-lived token in the system, newest first.
    Used by the leak-triage view in admin settings.
    """
    from backend.app.services.long_lived_tokens import list_all_tokens

    if current_user is None:
        raise HTTPException(status_code=403, detail="User session required")

    proof = await guard_accounts(db, [current_user._auth_capture])
    principal = await validate_captured(db, current_user._auth_capture, proof=proof)
    current_user = user_with_groups = principal.user
    if not user_with_groups.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin only",
        )
    records = await list_all_tokens(db)
    return [
        _long_lived_token_to_response(r) for r in records if _can_manage_long_lived_token(current_user, r.scope, "read")
    ]


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_long_lived_token(
    token_id: int,
    expected_identity: Annotated[str | None, Query(min_length=1, max_length=36)] = None,
    retired_only: bool = False,
    current_user: User = RequireAnyPermission(Permission.CAMERA_VIEW, Permission.API_KEYS_DELETE),
    db: AsyncSession = Depends(get_auth_db),
):
    """Revoke a current token or remove retired metadata. Owners manage their own; admins any."""
    import logging as _logging

    from backend.app.models.long_lived_token import LongLivedToken
    from backend.app.services.long_lived_tokens import remove_retired_token, revoke_token

    if current_user is None:
        raise HTTPException(status_code=403, detail="User session required")

    if retired_only and expected_identity is None:
        raise HTTPException(status_code=404, detail="Token not found")

    record = (await db.execute(select(LongLivedToken).where(LongLivedToken.id == token_id))).scalar_one_or_none()
    if record is None:
        raise HTTPException(status_code=404, detail="Token not found")

    captured_token_identity = record.token_identity
    captures = [current_user._auth_capture]
    if record.owner_identity:
        owner = await db.scalar(select(User).where(User.account_identity == record.owner_identity))
        if owner is not None:
            captures.append(AccountCapture(owner.account_identity, None, owner.id))
    proof = await guard_accounts(db, captures, require_active=False)
    principal = await validate_captured(db, current_user._auth_capture, proof=proof)
    current_user = principal.user
    record = await db.get(LongLivedToken, token_id, populate_existing=True)
    if (
        record is None
        or record.token_identity != captured_token_identity
        or (expected_identity is not None and record.token_identity != expected_identity)
    ):
        raise HTTPException(404, "Token not found")
    if not _can_manage_long_lived_token(current_user, record.scope, "delete"):
        raise HTTPException(status_code=403, detail="monitor_token_permission_denied")

    if record.user_id != current_user.id:
        # Reload for is_admin so admins can revoke any user's token (leak response).
        user_with_groups = (
            await db.execute(select(User).where(User.id == current_user.id).options(selectinload(User.groups)))
        ).scalar_one()
        if not user_with_groups.is_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You can only revoke your own tokens",
            )

    if retired_only:
        revoked = await remove_retired_token(db, token_id, expected_identity)
    else:
        revoked = await revoke_token(db, token_id)
    if not revoked:
        # Already revoked is treated as 404 for idempotency from the UI side.
        raise HTTPException(status_code=404, detail="Token not found or already revoked")
    _logging.getLogger(__name__).info(
        "Long-lived camera token revoked: id=%d by user=%s",
        token_id,
        current_user.username,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/encryption-status", response_model=EncryptionStatusResponse)
async def get_encryption_status(
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
    db: AsyncSession = Depends(get_auth_db),
) -> EncryptionStatusResponse:
    """Report at-rest encryption status for OIDC + TOTP secrets.

    Surfaces:
      (a) whether a key is configured and where it came from
      (b) how many rows are still legacy plaintext
      (c) whether decryption is broken (no key OR key cannot decrypt existing rows)
      (d) the count of rows skipped during the last re-encryption migration

    Gated on SETTINGS_UPDATE so Viewers (SETTINGS_READ only) cannot read the
    encryption status — admin/operator only.
    """
    import logging as _logging

    from sqlalchemy import case, func, not_

    from backend.app.core.database import get_migration_error_count
    from backend.app.core.encryption import get_key_source, is_encryption_active, mfa_decrypt
    from backend.app.models.oidc_provider import OIDCProvider
    from backend.app.models.user_totp import UserTOTP

    _enc_logger = _logging.getLogger(__name__)

    key_configured = is_encryption_active()
    key_source = get_key_source() or "none"

    try:
        oidc_row = await db.execute(
            select(
                func.sum(case((not_(OIDCProvider._client_secret_enc.like("fernet:%")), 1), else_=0)),
                func.sum(case((OIDCProvider._client_secret_enc.like("fernet:%"), 1), else_=0)),
            )
        )
        legacy_oidc, encrypted_oidc = oidc_row.one()
        totp_row = await db.execute(
            select(
                func.sum(case((not_(UserTOTP._secret_enc.like("fernet:%")), 1), else_=0)),
                func.sum(case((UserTOTP._secret_enc.like("fernet:%"), 1), else_=0)),
            )
        )
        legacy_totp, encrypted_totp = totp_row.one()
    except SQLAlchemyError:
        _enc_logger.exception("Failed to query encryption row counts")
        raise HTTPException(status_code=500, detail="Failed to retrieve encryption status")

    legacy_plaintext_rows = EncryptionRowCounts(
        oidc_providers=int(legacy_oidc or 0),
        user_totp=int(legacy_totp or 0),
    )
    encrypted_rows = EncryptionRowCounts(
        oidc_providers=int(encrypted_oidc or 0),
        user_totp=int(encrypted_totp or 0),
    )

    # Detect "wrong key" state — sample-decrypt one encrypted row to
    # distinguish "no key" from "key configured but cannot decrypt these
    # rows" (rotation / cross-deployment restore / wrong env override).
    decryption_broken = False
    total_encrypted = encrypted_rows.oidc_providers + encrypted_rows.user_totp
    if not key_configured and total_encrypted > 0:
        decryption_broken = True
    elif key_configured and total_encrypted > 0:
        sample_value: str | None = None
        try:
            if encrypted_rows.oidc_providers > 0:
                r = await db.execute(
                    select(OIDCProvider._client_secret_enc)
                    .where(OIDCProvider._client_secret_enc.like("fernet:%"))
                    .limit(1)
                )
                sample_value = r.scalar_one_or_none()
            if sample_value is None and encrypted_rows.user_totp > 0:
                r = await db.execute(select(UserTOTP._secret_enc).where(UserTOTP._secret_enc.like("fernet:%")).limit(1))
                sample_value = r.scalar_one_or_none()
        except SQLAlchemyError:
            _enc_logger.exception("Failed to query sample encrypted row for decryption probe")
            # Over-alert is safer than silent corruption — surface as broken.
            decryption_broken = True
            sample_value = None

        if sample_value:
            try:
                mfa_decrypt(sample_value)
            except RuntimeError:
                decryption_broken = True

    return EncryptionStatusResponse(
        key_configured=key_configured,
        key_source=key_source,
        legacy_plaintext_rows=legacy_plaintext_rows,
        encrypted_rows=encrypted_rows,
        decryption_broken=decryption_broken,
        migration_error_count=get_migration_error_count(),
    )
