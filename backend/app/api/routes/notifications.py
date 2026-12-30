"""API routes for notification providers."""

import json
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import delete, desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import RequirePermission, require_external_message_sender
from backend.app.core.credential_config import lock_credential_config
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.notification import PROVIDER_EVENT_DEFAULTS, NotificationLog, NotificationProvider
from backend.app.models.notification_live_activity import NotificationLiveActivity
from backend.app.models.notification_lock_screen_widget import NotificationLockScreenWidget
from backend.app.models.user import User
from backend.app.schemas.notification import (
    PHOTO_EVENTS,
    ExternalMessageIn,
    ExternalMessageOut,
    NotificationLogResponse,
    NotificationLogStats,
    NotificationProviderCreate,
    NotificationProviderResponse,
    NotificationProviderUpdate,
    NotificationTestRequest,
    NotificationTestResponse,
    ProviderEventInfo,
)
from backend.app.services import channel_failures
from backend.app.services.notification_credentials import (
    config_dict,
    provider_projection,
    resolve_provider_config,
    safe_provider_message,
)
from backend.app.services.notification_delivery import Delivery
from backend.app.services.notification_events import EVENT_CATALOG, catalog_rows, events_of_flag
from backend.app.services.notification_service import notification_service
from backend.app.services.notify_client import NotifyError, notify_credentials
from backend.app.services.notify_live_activities import notify_live_activities
from backend.app.services.notify_widgets import notify_widgets

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/notifications", tags=["notifications"])


# Telegram-specific coercion: per-event opt-in, quiet hours, digest opt-in and
# the printer scope all live on each TelegramChat row (m045/m157). The
# provider row only carries enabled + digest schedule. Events are coerced to
# the FULL list so any legacy fallback path consulting ``wants_event`` for a
# telegram provider stays dispatch-transparent.
def _notify_providers_changed() -> None:
    """Wake optional workers after a provider edit, without waiting for their HTTP work."""
    for worker in (notify_live_activities, notify_widgets):
        try:
            worker.providers_changed()
        except Exception:
            logger.exception("Could not refresh Notify worker configuration")


def _check_notify_config(config) -> None:
    """Upstream's Notify! validation, on the resolved config (ours: the browser never sends the token)."""
    try:
        if not isinstance(config, dict):
            raise NotifyError("Notify! configuration must be an object")
        notify_credentials(config)
    except NotifyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def _coerce_telegram_provider_fields(provider: NotificationProvider) -> None:
    if provider.provider_type != "telegram":
        return
    provider.subscribed_events = sorted(PROVIDER_EVENT_DEFAULTS)
    provider.quiet_hours_enabled = False
    provider.quiet_hours_start = None
    provider.quiet_hours_end = None
    # m157: the printer scope lives on each chat (``printer_ids``) — the last
    # provider-level telegram knob, retired like the rest.
    provider.printer_ids = None


async def _restart_bot_if_the_session_moved(providers_before: list[tuple[int, str]]) -> None:
    """Bounce the polling session only when the bots it should hold are no longer the ones it read.

    The session reads ONE thing: ``telegram_bot.current_bot_providers`` —
    every enabled telegram provider as ``(id, token)``, oldest first. So the
    three provider routes ask that reader before they write and again after
    they commit, and restart on a different answer. That is the whole rule,
    and it answers every case the same way: a rename, a digest time or any
    other config key (the same list); a token typed into a disabled provider
    or into a non-telegram one (the reader never returns either); a new
    enabled telegram provider, or one deleted, disabled, re-keyed or retyped
    (the list changed, and the session must gain or lose a bot). The id is
    part of each entry because a chat that writes to a bot is registered
    under that row (m180): a row swap behind the same token must re-point
    registration too.

    Every restart drops healthy ``getUpdates`` long polls — every bot's, the
    session being shared — and before the lifecycle lock it raced the start
    that replaced it (#50). That is why the question is asked of the reader
    rather than of the edited row: a per-row "did its token or enabled flag
    change" bounced the bot for edits it could not see, and would now miss
    the edits of every OTHER provider's bot.
    """
    from backend.app.services.telegram_bot import current_bot_providers, restart_telegram_bot

    if await current_bot_providers() != providers_before:
        await restart_telegram_bot()


def _provider_to_dict(provider: NotificationProvider) -> dict:
    """Convert a NotificationProvider model to a response dictionary."""
    from backend.app.services.telegram_bot import bot_status

    config = config_dict(provider.config)
    safe, configured, display = provider_projection(provider.provider_type, config)
    bot = bot_status(provider.id) if provider.provider_type == "telegram" and provider.enabled else None
    return {
        "id": provider.id,
        "name": provider.name,
        "provider_type": provider.provider_type,
        "enabled": provider.enabled,
        "config": safe,
        "secrets_configured": configured,
        "destination_display": display,
        # Print lifecycle events
        # All 34 event booleans, computed from the JSON subscription list
        # (m157) — the wire contract is unchanged.
        **provider.events_map(),
        # Quiet hours
        "progress_min_duration_minutes": provider.progress_min_duration_minutes,
        "quiet_hours_enabled": provider.quiet_hours_enabled,
        "quiet_hours_start": provider.quiet_hours_start,
        "quiet_hours_end": provider.quiet_hours_end,
        "attach_photo": provider.attach_photo is not False,
        "photo_skip_events": provider.photo_skip_events or [],
        # Daily digest
        "daily_digest_enabled": provider.daily_digest_enabled,
        "daily_digest_time": provider.daily_digest_time,
        # Printer filter
        "printer_ids": provider.printer_ids,
        # Status tracking
        "last_success": provider.last_success,
        "last_error": safe_provider_message(provider.last_error, provider.provider_type, config)
        if provider.last_error
        else None,
        "last_error_at": provider.last_error_at,
        "bot_state": bot.state if bot else None,
        "bot_error": safe_provider_message(bot.error, provider.provider_type, config) if bot and bot.error else None,
        **channel_failures.shown(provider),
        # Timestamps
        "created_at": provider.created_at,
        "updated_at": provider.updated_at,
    }


def _telegram_bot_token(config: str | dict | None) -> str:
    """The ``bot_token`` a provider's config carries, stripped; empty when it carries none.

    ``config`` is a JSON string on a stored row and a dict in flight. A row
    that arrived some other way than these routes — a restore, a hand edit —
    can hold something that is not JSON at all: it carries no token, and it
    must never turn provider CRUD into a 500 — the same allowance
    ``telegram_bot``'s token reader and m180's ``dedupe_tokens`` make.
    """
    if isinstance(config, str):
        try:
            config = json.loads(config)
        except ValueError:
            return ""
    token = config.get("bot_token") if isinstance(config, dict) else None
    return token.strip() if isinstance(token, str) else ""


async def _telegram_token_owner(db: AsyncSession, token: str, *, except_id: int | None) -> NotificationProvider | None:
    """The telegram provider other than ``except_id`` already holding ``token`` — oldest first.

    A telegram provider row IS a bot (its token), and Telegram serves one
    ``getUpdates`` consumer per token: two rows behind one token are one bot
    polled twice — a 409 from Telegram — once every enabled provider gets
    its own poller. m180 cleaned up the installs that already carried such a
    pair; this is what keeps a new one from being written.

    ``enabled`` is deliberately not asked. A switched-off row still owns its
    bot, and admitting a duplicate beside it would only postpone the clash
    to whenever somebody switches it back on. A provider of another type is
    not a bot, so the same string in its config owns nothing.
    """
    if not token:
        return None
    result = await db.execute(
        select(NotificationProvider)
        .where(NotificationProvider.provider_type == "telegram")
        .order_by(NotificationProvider.id)
    )
    for other in result.scalars().all():
        if other.id == except_id:
            continue
        if _telegram_bot_token(other.config) == token:
            return other
    return None


async def _refuse_a_second_row_behind_one_token(db: AsyncSession, provider: NotificationProvider) -> None:
    """Refuse a telegram row whose token another telegram row already owns.

    Asked of the FINAL shape of the row in both writing routes, because a
    retype into telegram brings its config with it. A row that has not been
    added to the session yet has no id, which is exactly the "skip nothing"
    the create path wants.

    In the update route the refusal lands after the incoming fields were
    applied and before the commit: the request ends without one and
    ``get_db`` rolls its session back, so nothing of the refused edit is
    persisted.
    """
    if provider.provider_type != "telegram":
        return
    owner = await _telegram_token_owner(db, _telegram_bot_token(provider.config), except_id=provider.id)
    if owner is not None:
        raise HTTPException(
            status_code=409,
            detail=f"This bot token is already used by Telegram provider '{owner.name}'",
        )


# ============================================================================
# Provider List/Create Routes (no path parameters)
# ============================================================================


@router.get("/", response_model=list[NotificationProviderResponse])
async def list_notification_providers(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.NOTIFICATIONS_READ),
):
    """List all notification providers."""
    result = await db.execute(select(NotificationProvider).order_by(NotificationProvider.created_at.desc()))
    providers = result.scalars().all()

    return [_provider_to_dict(provider) for provider in providers]


@router.post("/", response_model=NotificationProviderResponse)
async def create_notification_provider(
    provider_data: NotificationProviderCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.NOTIFICATIONS_CREATE),
):
    """Create a new notification provider."""
    from backend.app.services.telegram_bot import current_bot_providers

    await lock_credential_config(db)
    config = resolve_provider_config(
        provider_data.provider_type.value,
        provider_data.config,
        provider_data.secret_actions,
        creating=True,
        enabled=provider_data.enabled,
    )
    # Ours (G01): only a disabled provider without its token skips the check; enabling it checks again.
    if provider_data.provider_type.value == "notify" and (
        provider_data.enabled or (isinstance(config, dict) and config.get("token"))
    ):
        _check_notify_config(config)

    # Asked BEFORE the write; compared again after the commit (see the helper).
    bot_providers_before = await current_bot_providers()

    provider = NotificationProvider(
        name=provider_data.name,
        provider_type=provider_data.provider_type.value,
        enabled=provider_data.enabled,
        config=json.dumps(config),
        # One JSON list instead of 34 boolean kwargs (m157): the schema
        # still speaks booleans; they fold into the explicit list here.
        subscribed_events=sorted(field for field in PROVIDER_EVENT_DEFAULTS if getattr(provider_data, field)),
        # Quiet hours
        progress_min_duration_minutes=provider_data.progress_min_duration_minutes,
        quiet_hours_enabled=provider_data.quiet_hours_enabled,
        quiet_hours_start=provider_data.quiet_hours_start,
        quiet_hours_end=provider_data.quiet_hours_end,
        # Daily digest
        attach_photo=provider_data.attach_photo,
        photo_skip_events=provider_data.photo_skip_events,
        daily_digest_enabled=provider_data.daily_digest_enabled,
        daily_digest_time=provider_data.daily_digest_time,
        # Printer filter
        printer_ids=provider_data.printer_ids,
    )

    _coerce_telegram_provider_fields(provider)
    await _refuse_a_second_row_behind_one_token(db, provider)
    db.add(provider)
    await db.commit()
    await db.refresh(provider)

    logger.info("Created notification provider: %s (%s)", provider.name, provider.provider_type)
    if provider.provider_type == "notify":
        _notify_providers_changed()

    # A new row is the bot's only if the reader now answers with it — a
    # disabled one, a non-telegram one, or a second enabled telegram row
    # behind an older one changes nothing the poller runs on.
    await _restart_bot_if_the_session_moved(bot_providers_before)

    return _provider_to_dict(provider)


# ============================================================================
# Static Path Routes (must come BEFORE parameterized routes)
# ============================================================================


@router.post("/test-config", response_model=NotificationTestResponse)
async def test_notification_config(
    test_request: NotificationTestRequest,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.NOTIFICATIONS_CREATE),
):
    """Test notification configuration before saving."""
    if test_request.provider_id is not None:
        raise HTTPException(403, "Use the addressed provider draft test with update permission")
    config = resolve_provider_config(
        test_request.provider_type.value, test_request.config, test_request.secret_actions, creating=True
    )
    await db.commit()
    success, message = await notification_service.send_test_notification(test_request.provider_type.value, config, db)
    message = safe_provider_message(message, test_request.provider_type.value, config)

    return NotificationTestResponse(success=success, message=message)


@router.post("/test-all")
async def test_all_notification_providers(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.NOTIFICATIONS_UPDATE),
):
    """Send a test notification to all enabled providers."""
    await lock_credential_config(db)
    result = await db.execute(
        select(NotificationProvider)
        .where(NotificationProvider.enabled.is_(True))
        .order_by(NotificationProvider.id)
        .execution_options(populate_existing=True)
    )
    providers = result.scalars().all()
    frozen = [(p.id, p.name, p.provider_type, p.config) for p in providers]
    await db.commit()

    if not providers:
        return {"tested": 0, "success": 0, "failed": 0, "results": []}

    results = []
    success_count = 0
    failed_count = 0

    for provider_id, provider_name, provider_type, stored in frozen:
        config = config_dict(stored)
        delivery = Delivery.of(
            await notification_service.send_test_notification(provider_type, config, db, provider_id=provider_id)
        )
        success, message = delivery
        message = safe_provider_message(message, provider_type, config)
        await db.commit()  # what the message was built from was read before the network
        await channel_failures.tested(db, provider_id, delivery, sent_config=stored)
        provider = await db.get(NotificationProvider, provider_id)

        # Update provider status
        if success:
            if provider is not None:
                provider.last_success = datetime.now(timezone.utc)
            success_count += 1
        else:
            if provider is not None:
                provider.last_error = message
                provider.last_error_at = datetime.now(timezone.utc)
            failed_count += 1

        results.append(
            {
                "provider_id": provider_id,
                "provider_name": provider_name,
                "provider_type": provider_type,
                "success": success,
                "message": message,
            }
        )
        # Never carry a previous provider's pending status write through the
        # next sender's template query/autoflush and network operation.
        await db.commit()

    await db.commit()

    return {
        "tested": len(providers),
        "success": success_count,
        "failed": failed_count,
        "results": results,
    }


# ============================================================================
# Notification Log Routes (must come BEFORE /{provider_id} routes)
# ============================================================================


@router.post("/external-message", response_model=ExternalMessageOut)
async def send_external_message(
    payload: ExternalMessageIn,
    db: AsyncSession = Depends(get_db),
    sender=Depends(require_external_message_sender()),
):
    """Another program tells the farm's people something (spec external-app-messages-spec).

    An API key with ``can_send_notifications`` whose owner may manage notifications; 20 messages a minute
    per key. The message reaches everybody's inbox and every provider and Telegram chat that turned
    «External app» on, always with its sender.
    """
    from backend.app.services import external_messages

    retry_after = external_messages.admit(sender.api_key_id)
    if retry_after is not None:
        raise HTTPException(
            429,
            "Too many messages from this API key; try again in a minute",
            headers={"Retry-After": str(retry_after)},
        )
    return await notification_service.on_external_app_message(
        db,
        sender=sender,
        title=payload.title,
        message=payload.message,
        level=payload.level,
        link=payload.link,
    )


@router.get("/photos/{filename}")
async def get_notification_photo(filename: str):
    """A short-lived copy of a camera frame a notification linked to.

    Anonymous on purpose: Home Assistant, Bark, a Slack-format webhook and
    whoever opens ``{finish_photo_url}`` from a chat fetch it with no session.
    The unguessable name is the credential and opens this one picture for three
    days (``utils/notification_photos``); anything else is a 404. Declared above
    ``GET /{provider_id}`` or ``photos`` would parse as an id.
    """
    from fastapi.responses import FileResponse

    from backend.app.utils.notification_photos import find_notification_photo

    photo_path = find_notification_photo(filename)
    if photo_path is None:
        raise HTTPException(404, "Photo not found")
    return FileResponse(path=photo_path, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@router.get("/events", response_model=list[ProviderEventInfo])
async def list_provider_events(
    _: User | None = RequirePermission(Permission.NOTIFICATIONS_READ),
):
    """Every event a provider can subscribe to, in catalog display order.

    ⚠️ Declared before ``GET /{provider_id}`` on purpose: FastAPI matches in
    declaration order, so the other way round "events" is read as a provider id
    and the route answers 422. ``/logs`` sits above for the same reason.

    The frontend renders its toggles from this, so a flag added to
    ``PROVIDER_EVENT_DEFAULTS`` appears in the UI with no frontend change.
    """
    order = {event: i for i, (event, _meta) in enumerate(catalog_rows())}
    severity_rank = {"error": 0, "warning": 1, "info": 2}
    rows: list[tuple[int, ProviderEventInfo]] = []
    for flag, default in PROVIDER_EVENT_DEFAULTS.items():
        events = events_of_flag(flag)
        metas = [EVENT_CATALOG[e] for e in events]
        # An aggregate takes the strictest severity of its events: the row is one
        # switch, and it must look as serious as the worst thing it can silence.
        severity = min((m.severity for m in metas), key=lambda s: severity_rank.get(s, 9), default="info")
        group = metas[0].group if metas else "printer"
        rows.append(
            (
                min((order[e] for e in events), default=len(order)),
                ProviderEventInfo(
                    flag=flag,
                    event_types=events,
                    group=group,
                    severity=severity,
                    default=default,
                    photo=bool(events) and set(events) <= PHOTO_EVENTS,
                ),
            )
        )
    rows.sort(key=lambda r: r[0])
    return [info for _rank, info in rows]


def _log_scope(request: Request):
    from backend.app.core.printer_scope import request_printer_scope, where as printer_scope_where

    return printer_scope_where(request_printer_scope(request), NotificationLog.printer_id)


@router.get("/logs", response_model=list[NotificationLogResponse])
async def get_notification_logs(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    provider_id: int | None = Query(default=None),
    event_type: str | None = Query(default=None),
    success: bool | None = Query(default=None),
    days: int | None = Query(default=7, ge=1, le=90, description="Filter logs from the last N days"),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.NOTIFICATIONS_READ),
):
    """Get notification logs with optional filters — of the printers the caller reaches, and the
    entries of no printer (N62)."""
    query = select(NotificationLog).order_by(desc(NotificationLog.created_at))
    if (in_scope := _log_scope(request)) is not None:
        query = query.where(in_scope)

    # Apply filters
    if provider_id is not None:
        query = query.where(NotificationLog.provider_id == provider_id)
    if event_type is not None:
        query = query.where(NotificationLog.event_type == event_type)
    if success is not None:
        query = query.where(NotificationLog.success == success)
    if days is not None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        query = query.where(NotificationLog.created_at >= cutoff)

    query = query.offset(offset).limit(limit)

    result = await db.execute(query)
    logs = result.scalars().all()

    # Get provider info for each log
    response = []
    providers_cache: dict[int, NotificationProvider | None] = {}

    for log in logs:
        if log.provider_id not in providers_cache:
            provider_result = await db.execute(
                select(NotificationProvider).where(NotificationProvider.id == log.provider_id)
            )
            providers_cache[log.provider_id] = provider_result.scalar_one_or_none()

        provider = providers_cache[log.provider_id]
        response.append(
            NotificationLogResponse(
                id=log.id,
                provider_id=log.provider_id,
                provider_name=provider.name if provider else None,
                provider_type=provider.provider_type if provider else None,
                event_type=log.event_type,
                title=safe_provider_message(
                    log.title,
                    provider.provider_type if provider else "",
                    config_dict(provider.config) if provider else {},
                ),
                message=safe_provider_message(
                    log.message,
                    provider.provider_type if provider else "",
                    config_dict(provider.config) if provider else {},
                ),
                success=log.success,
                error_message=safe_provider_message(
                    log.error_message,
                    provider.provider_type if provider else "",
                    config_dict(provider.config) if provider else {},
                )
                if log.error_message
                else None,
                printer_id=log.printer_id,
                printer_name=log.printer_name,
                created_at=log.created_at,
            )
        )

    return response


@router.get("/logs/stats", response_model=NotificationLogStats)
async def get_notification_log_stats(
    request: Request,
    days: int = Query(default=7, ge=1, le=90, description="Statistics for the last N days"),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.NOTIFICATIONS_READ),
):
    """Get notification log statistics — counted over the entries the caller sees (N62)."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    in_scope = _log_scope(request)
    visible = [in_scope] if in_scope is not None else []

    # Total counts
    total_result = await db.execute(
        select(func.count(NotificationLog.id)).where(NotificationLog.created_at >= cutoff, *visible)
    )
    total = total_result.scalar() or 0

    success_result = await db.execute(
        select(func.count(NotificationLog.id)).where(
            NotificationLog.created_at >= cutoff, NotificationLog.success.is_(True), *visible
        )
    )
    success_count = success_result.scalar() or 0

    # By event type
    event_result = await db.execute(
        select(NotificationLog.event_type, func.count(NotificationLog.id))
        .where(NotificationLog.created_at >= cutoff, *visible)
        .group_by(NotificationLog.event_type)
    )
    by_event_type = {row[0]: row[1] for row in event_result.fetchall()}

    # By provider (need to join to get name)
    provider_result = await db.execute(
        select(NotificationProvider.name, func.count(NotificationLog.id))
        .join(NotificationProvider, NotificationLog.provider_id == NotificationProvider.id)
        .where(NotificationLog.created_at >= cutoff, *visible)
        .group_by(NotificationProvider.name)
    )
    by_provider = {row[0]: row[1] for row in provider_result.fetchall()}

    return NotificationLogStats(
        total=total,
        success_count=success_count,
        failure_count=total - success_count,
        by_event_type=by_event_type,
        by_provider=by_provider,
    )


@router.delete("/logs")
async def clear_notification_logs(
    older_than_days: int = Query(default=30, ge=1, description="Delete logs older than N days"),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.NOTIFICATIONS_DELETE),
):
    """Clear old notification logs."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)

    result = await db.execute(delete(NotificationLog).where(NotificationLog.created_at < cutoff))
    await db.commit()

    deleted_count = result.rowcount
    logger.info("Deleted %s notification logs older than %s days", deleted_count, older_than_days)

    return {"deleted": deleted_count, "message": f"Deleted {deleted_count} logs older than {older_than_days} days"}


# ============================================================================
# Provider Instance Routes (parameterized - must come LAST)
# ============================================================================


@router.get("/{provider_id}", response_model=NotificationProviderResponse)
async def get_notification_provider(
    provider_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.NOTIFICATIONS_READ),
):
    """Get a specific notification provider."""
    result = await db.execute(select(NotificationProvider).where(NotificationProvider.id == provider_id))
    provider = result.scalar_one_or_none()

    if not provider:
        raise HTTPException(status_code=404, detail="Notification provider not found")

    return _provider_to_dict(provider)


@router.patch("/{provider_id}", response_model=NotificationProviderResponse)
async def update_notification_provider(
    provider_id: int,
    update_data: NotificationProviderUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.NOTIFICATIONS_UPDATE),
):
    """Update a notification provider."""
    await lock_credential_config(db)
    result = await db.execute(
        select(NotificationProvider)
        .where(NotificationProvider.id == provider_id)
        .execution_options(populate_existing=True)
    )
    provider = result.scalar_one_or_none()

    if not provider:
        raise HTTPException(status_code=404, detail="Notification provider not found")

    from backend.app.services.telegram_bot import current_bot_providers

    # Read what the bot runs on BEFORE the update touches the row — the
    # comparison after the commit is the whole point (see below).
    bot_providers_before = await current_bot_providers()

    # m180 switches an old duplicate token off but preserves that provider
    # row and its settings. Such a row must remain editable: a rename or a
    # digest preference cannot make the already-present collision worse.
    # Capture its identity before applying the PATCH, so the exception below
    # cannot admit a new collision or turn the disabled duplicate back on.
    old_provider_type = provider.provider_type
    old_config = config_dict(provider.config)
    old_bot_token = _telegram_bot_token(provider.config)
    old_enabled = bool(provider.enabled)
    old_token_owner = (
        await _telegram_token_owner(db, old_bot_token, except_id=provider.id)
        if old_provider_type == "telegram"
        else None
    )

    # Update only provided fields
    update_dict = update_data.model_dump(exclude_unset=True)
    kind = update_data.provider_type.value if update_data.provider_type is not None else provider.provider_type
    if (
        "config" in update_dict
        or update_data.secret_actions is not None
        or kind != provider.provider_type
        or update_data.enabled is True
    ):
        resolved_config = resolve_provider_config(
            kind,
            update_data.config,
            update_data.secret_actions,
            stored=provider.config,
            stored_type=provider.provider_type,
            enabled=provider.enabled if update_data.enabled is None else update_data.enabled,
            validate_required=update_data.enabled is True,
        )
        update_dict["config"] = resolved_config
    # Ours (G01): only a disabled provider without its token skips the check; enabling it checks again.
    notify_config = update_dict.get("config", old_config)
    if kind == "notify" and (
        (provider.enabled if update_data.enabled is None else update_data.enabled)
        or (isinstance(notify_config, dict) and notify_config.get("token"))
    ):
        _check_notify_config(notify_config)

    for key, value in update_dict.items():
        if key == "config" and value is not None:
            setattr(provider, key, json.dumps(value))
        elif key == "provider_type" and value is not None:
            setattr(provider, key, value.value)
        elif key in PROVIDER_EVENT_DEFAULTS:
            # Event booleans fold into the JSON subscription list (m157);
            # the wire contract still speaks per-event booleans.
            if value is not None:
                provider.set_event(key, bool(value))
        else:
            setattr(provider, key, value)

    _coerce_telegram_provider_fields(provider)
    collision_was_already_present = (
        old_token_owner is not None
        and provider.provider_type == old_provider_type
        and _telegram_bot_token(provider.config) == old_bot_token
        and bool(provider.enabled) == old_enabled
    )
    if not collision_was_already_present:
        await _refuse_a_second_row_behind_one_token(db, provider)

    if (provider.provider_type, config_dict(provider.config), bool(provider.enabled)) != (
        old_provider_type,
        old_config,
        old_enabled,
    ):
        await channel_failures.reset_channel(db, provider_id)

    if old_provider_type == "notify":
        effective_config = config_dict(provider.config)
        remove_widgets = (
            provider.provider_type != "notify"
            or not provider.enabled
            or effective_config.get("lock_screen_widgets") is not True
        )
        # Ours: a provider names its printers in a list (NULL: all of them).
        if remove_widgets or provider.printer_ids is not None:
            condition = NotificationLockScreenWidget.provider_id == provider_id
            if not remove_widgets:
                condition = condition & NotificationLockScreenWidget.printer_id.not_in(provider.printer_ids)
            # Persist opt-out before returning, even if the user immediately
            # opts back in. The worker finishes cleanup before creating anew.
            await db.execute(
                update(NotificationLockScreenWidget)
                .where(condition)
                .values(state="deleting", failures=0, next_attempt_at=None)
            )

    await db.commit()
    await db.refresh(provider)

    new_config = config_dict(provider.config)
    notify_changed = old_provider_type != provider.provider_type or any(
        old_config.get(key) != new_config.get(key) for key in ("device_id", "token")
    )
    # Refresh opened a new read transaction; close it before queueing remote cleanup.
    await db.commit()
    if old_provider_type == "notify" and notify_changed:
        await notify_live_activities.schedule_cleanup(provider_id, old_config)
        await notify_widgets.schedule_cleanup(provider_id, old_config)
    if old_provider_type == "notify" or provider.provider_type == "notify":
        _notify_providers_changed()

    logger.info("Updated notification provider: %s", provider.name)

    # A new token on the bot's row, an enabled/disabled flip that moves the
    # reader, or a retype into or out of telegram makes the running poller
    # wrong; a rename, a digest time, any other config key — or a token on a
    # row the reader never returns — does not. Restarting for those dropped a
    # healthy long poll on every save and, before the lifecycle lock, raced
    # the start that replaced it.
    await _restart_bot_if_the_session_moved(bot_providers_before)

    return _provider_to_dict(provider)


@router.delete("/{provider_id}")
async def delete_notification_provider(
    provider_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.NOTIFICATIONS_DELETE),
):
    """Delete a notification provider."""
    await lock_credential_config(db)
    result = await db.execute(
        select(NotificationProvider)
        .where(NotificationProvider.id == provider_id)
        .execution_options(populate_existing=True)
    )
    provider = result.scalar_one_or_none()

    if not provider:
        raise HTTPException(status_code=404, detail="Notification provider not found")

    from backend.app.services.telegram_bot import current_bot_providers

    name = provider.name
    bot_providers_before = await current_bot_providers()
    # A telegram provider IS a bot, and its chats exist for that bot alone
    # (m180): they go with it. Done here because SQLite never gets
    # ``PRAGMA foreign_keys``; the CASCADE on the column is the PostgreSQL
    # backstop, not the mechanism.
    removed_chats = 0
    if provider.provider_type == "telegram":
        from backend.app.models.telegram_chat import TelegramChat

        # The channel's row before its chats, as the minute review takes them.
        await channel_failures.hold(db, provider.id)
        removed_chats = (
            await db.execute(delete(TelegramChat).where(TelegramChat.provider_id == provider.id))
        ).rowcount or 0
    notify = provider.provider_type == "notify"
    if notify:
        # Capture the owned tiles and widgets for remote cleanup while the rows that name them
        # still exist; HTTP never delays this request. Ours: no intermediate commit (upstream
        # commits enabled=False first) -- it would release the credential anchor held above.
        config = config_dict(provider.config)
        await notify_live_activities.schedule_cleanup(provider.id, config)
        await notify_widgets.schedule_cleanup(provider.id, config)
        await db.execute(delete(NotificationLiveActivity).where(NotificationLiveActivity.provider_id == provider.id))
        await db.execute(
            delete(NotificationLockScreenWidget).where(NotificationLockScreenWidget.provider_id == provider.id)
        )
    await db.delete(provider)
    await db.commit()
    if notify:
        _notify_providers_changed()

    logger.info("Deleted notification provider: %s (with %d Telegram chat(s))", name, removed_chats)

    # The bot may have been polling on this row's token, so it has to let go
    # of it and pick up the next enabled provider's, if any. A row the reader
    # never returned — disabled, not telegram, or a younger enabled one — was
    # never its source, and dropping the poll for it buys nothing.
    await _restart_bot_if_the_session_moved(bot_providers_before)

    return {"message": f"Notification provider '{name}' deleted"}


@router.post("/{provider_id}/test-config", response_model=NotificationTestResponse)
async def test_provider_draft(
    provider_id: int,
    draft: NotificationTestRequest,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.NOTIFICATIONS_UPDATE),
):
    await lock_credential_config(db)
    provider = (
        await db.execute(
            select(NotificationProvider)
            .where(NotificationProvider.id == provider_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if provider is None:
        raise HTTPException(404, "Notification provider not found")
    if draft.provider_id is not None and draft.provider_id != provider_id:
        raise HTTPException(422, "Provider identity mismatch")
    kind = draft.provider_type.value
    config = resolve_provider_config(
        kind, draft.config, draft.secret_actions, stored=provider.config, stored_type=provider.provider_type
    )
    # A running bot owns the stored token, not an arbitrary replacement draft.
    # Only an unchanged effective token can reuse its addressed chat set/bot.
    reuse_provider = (
        provider_id
        if kind == "telegram"
        and provider.provider_type == kind
        and _telegram_bot_token(config) == _telegram_bot_token(provider.config)
        else None
    )
    await db.commit()
    success, message = await notification_service.send_test_notification(kind, config, db, provider_id=reuse_provider)
    return NotificationTestResponse(success=success, message=safe_provider_message(message, kind, config))


@router.post("/{provider_id}/test", response_model=NotificationTestResponse)
async def test_notification_provider(
    provider_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.NOTIFICATIONS_UPDATE),
):
    """Send a test notification using an existing provider."""
    await lock_credential_config(db)
    result = await db.execute(
        select(NotificationProvider)
        .where(NotificationProvider.id == provider_id)
        .execution_options(populate_existing=True)
    )
    provider = result.scalar_one_or_none()

    if not provider:
        raise HTTPException(status_code=404, detail="Notification provider not found")

    config = config_dict(provider.config)
    kind, stored = provider.provider_type, provider.config
    await db.commit()
    delivery = Delivery.of(await notification_service.send_test_notification(kind, config, db, provider_id=provider_id))
    success, message = delivery
    message = safe_provider_message(message, kind, config)
    await db.commit()  # what the message was built from was read before the network
    await channel_failures.tested(db, provider_id, delivery, sent_config=stored)

    # Update provider status
    if success:
        provider.last_success = datetime.now(timezone.utc)
    else:
        provider.last_error = message
        provider.last_error_at = datetime.now(timezone.utc)

    await db.commit()

    return NotificationTestResponse(success=success, message=message)
