"""Notification service for sending push notifications via various providers."""

import asyncio
import html
import json
import logging
import re
import smtplib
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from sqlalchemy import delete, inspect, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._url_safety import assert_safe_lan_service_url
from backend.app.core.config import APP_VERSION
from backend.app.models.notification import NotificationDigestQueue, NotificationLog, NotificationProvider
from backend.app.models.notification_template import NotificationTemplate
from backend.app.services import notification_inbox
from backend.app.services.homeassistant import integration_is_on
from backend.app.services.notification_credentials import (
    config_dict,
    credential_safe_sender,
    email_auth_enabled,
    gotify_server,
    ntfy_server,
    safe_provider_message,
)
from backend.app.services.notification_delivery import ChatDelivery, Delivery
from backend.app.services.notification_digest import MESSAGE_LIMIT, digest_messages
from backend.app.services.notification_events import SENSOR_ALERT_FIELDS
from backend.app.services.notify_client import NotifyClient, NotifyError, notify_credentials, notify_supports_photos
from backend.app.utils import tray_ids

logger = logging.getLogger(__name__)

_internal_templates_ready = False

# Whom a refusal of Telegram is about: the chat (the bot is blocked there, the chat is gone or moved, it gets too
# many messages) or the token. 404 is how Telegram answers a token of the wrong shape. Anything else is Telegram's
# own trouble.
_TELEGRAM_ANSWER_ABOUT = {400: "chat", 403: "chat", 429: "chat", 401: "token", 404: "token"}


def _journal_error(delivery: Delivery) -> str | None:
    """What the notification log says went wrong; for a message some chats got, which of them did not."""
    if not delivery.success:
        return delivery.detail
    return delivery.reason if any(not chat.ok for chat in delivery.chats) else None


async def _reload_if_expired(db: AsyncSession, provider: NotificationProvider) -> None:
    """Read a channel again after a rollback: that expires every row of the session, and touching one needs I/O."""
    if isinstance(provider, NotificationProvider) and inspect(provider).expired:
        await db.refresh(provider)


def _unscoped_chat(chat: Any) -> bool:
    """The chat-side half of ``_get_providers_for_event(unscoped_only=True)``.

    A Telegram provider row carries no printer scope - each chat does - so the
    provider-side rule passes every bot, and ``allows_printer(None)`` then
    passes every chat. News that belongs to no printer and is NOT farm-wide
    (a room sensor, the AutoQueue's waiting digest) hands this to the chat
    fan-out, so a chat limited to some printers is left out exactly as a
    limited provider is. The chat stays the authority; nothing is added to the
    provider.
    """
    return chat.printer_scope() is None


def begin_internal_template_reconcile() -> None:
    global _internal_templates_ready
    _internal_templates_ready = False


def complete_internal_template_reconcile() -> None:
    global _internal_templates_ready
    _internal_templates_ready = True


def fail_internal_template_reconcile() -> None:
    begin_internal_template_reconcile()


class InternalTemplateNotReady(Exception):
    """A retryable informational-channel condition, never an auth barrier."""


async def render_internal_event(db: AsyncSession, event_type: str, variables: dict[str, Any]) -> tuple[str, str]:
    """Fresh, strict internal render. No ORM cache, fallback, commit or nested SQL."""
    from backend.app.i18n import current_language
    from backend.app.models.settings import Settings
    from backend.app.services.notification_events import EVENT_CATALOG, IN_APP_ONLY_EVENTS

    if not _internal_templates_ready or event_type not in IN_APP_ONLY_EVENTS or event_type not in EVENT_CATALOG:
        raise InternalTemplateNotReady()
    with db.no_autoflush:
        language = (
            await db.execute(select(Settings.value).where(Settings.key == "language"))
        ).scalar_one_or_none() or "en"
        if language not in {"en", "uk"} or language != current_language():
            raise InternalTemplateNotReady()
        # Required shipped locale must exist; an absent or malformed catalog
        # must not silently produce an English/event-name fallback.
        try:
            shipped = json.loads(
                (Path(__file__).parent.parent / "data" / f"notification_templates_{language}.json").read_text(
                    encoding="utf-8"
                )
            )
            if not shipped[event_type]["title_template"] or not shipped[event_type]["body_template"]:
                raise InternalTemplateNotReady()
        except (OSError, ValueError, KeyError, TypeError):
            raise InternalTemplateNotReady() from None
        row = (
            await db.execute(
                select(NotificationTemplate.title_template, NotificationTemplate.body_template).where(
                    NotificationTemplate.event_type == event_type
                )
            )
        ).one_or_none()
    if row is None or not row.title_template or not row.body_template:
        raise InternalTemplateNotReady()
    values = {**variables, "app_name": "BamDude", "timestamp": datetime.utcnow().strftime("%Y-%m-%d %H:%M")}
    required = set(re.findall(r"\{([a-z_]+)\}", row.title_template + row.body_template))
    if not required <= values.keys():
        raise InternalTemplateNotReady()
    service = NotificationService()
    return service._render_template(row.title_template, values), service._render_template(row.body_template, values)


# Honest User-Agent — matches every other outbound httpx client in the codebase
# (bambu_cloud, makerworld, firmware_check, inventory). This client previously
# leaked python-httpx/<version>, both inconsistent with the rest of the project
# and a more obvious bot signature for upstream WAFs (upstream Bambuddy #1534).
_USER_AGENT = f"BamDude/{APP_VERSION} (+https://github.com/kainpl/bamdude)"

# iOS interruption levels bark-server accepts. Anything else is dropped from the
# payload rather than forwarded — see ``_send_bark``.
# How long a daily digest that could not be delivered keeps its events for the
# next attempt. Two daily attempts; after that the events are dropped unsent
# rather than arriving as news from another week.
DIGEST_RETRY_HOURS = 48
# How many minutes a look at the digests that took long, a service that would not answer, may be caught up with.
# More of them passed: the computer slept, or its clock was set.
_DIGEST_CATCH_UP = 30

_BARK_INTERRUPTION_LEVELS = frozenset({"active", "timeSensitive", "critical", "passive"})


def _event_priority_level(config: dict, event_type: str | None) -> int | None:
    """The 1-5 priority level mapped to this event in config.event_priorities.

    1=min, 2=low, 3=default, 4=high, 5=urgent, as the dialog writes them for
    ntfy (#990) and Gotify (upstream #2743). None when the event has no valid entry.

    The dialog keys the map by the provider's toggle column ("on_print_failed")
    while every sender passes the bare event name ("print_failed"), so the lookup
    used to miss for every real notification (upstream #3139). Both spellings,
    bare first — stored configs keep working unmigrated.
    """
    event_priorities = config.get("event_priorities") or {}
    if not event_type or not isinstance(event_priorities, dict):
        return None
    raw = event_priorities.get(event_type)
    if raw is None and not event_type.startswith("on_"):
        raw = event_priorities.get(f"on_{event_type}")
    try:
        level = int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None
    if level is not None and 1 <= level <= 5:
        return level
    return None


# Gotify priorities run 0-10; its Android app stays silent below 4 and pops
# the notification up from 8. The dialog's five levels map onto those bands.
_GOTIFY_PRIORITY_BY_LEVEL = {1: 0, 2: 2, 3: 5, 4: 8, 5: 10}


def _looks_like_cloudflare_challenge(response: httpx.Response) -> bool:
    """Return True if ``response`` looks like a Cloudflare mitigation interstitial
    (JS challenge / managed challenge / block page) rather than a legitimate
    response passed through Cloudflare.

    Self-hosted servers behind Cloudflare (Tunnel, "Bot Fight Mode", "Under
    Attack" mode) intercept non-browser clients at the edge and return a
    challenge HTML page instead of forwarding to the origin, so we never reach
    the user's actual ntfy backend. Cloudflare cannot be defeated from a Python
    client; we detect the shape so the UI can say so instead of dumping raw HTML.

    Detection deliberately does NOT rely on ``Server: cloudflare`` alone — CF
    adds that header to every response it proxies (success AND legitimate origin
    errors), so a real 401 "wrong token" from a CF-fronted ntfy would
    false-positive. Reliable signals: the ``cf-mitigated`` header (set only when
    CF actively mitigates) and the challenge body shape.
    """
    if response.headers.get("cf-mitigated"):
        return True
    content_type = (response.headers.get("content-type") or "").lower()
    if "html" not in content_type:
        return False
    body = (response.text or "")[:1024].lower()
    return "just a moment" in body or "cf-chl-bypass" in body or "cf-chl-opt" in body or "challenge-platform" in body


_HA_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def _pause_between(messages: int) -> float:
    """Seconds between the messages of one digest: Telegram asks for one a second to a chat, 20 a minute to a group."""
    return 1.0 if messages <= 20 else 3.0


def _is_ha_action(provider: Any) -> bool:
    """True for a Home Assistant provider set to run an action (upstream #2778).

    An action is a service call per event: it has no text to collect into a daily digest, and no
    place for a photo.
    """
    if provider.provider_type != "homeassistant":
        return False
    config = provider.config
    if isinstance(config, str):
        try:
            config = json.loads(config)
        except json.JSONDecodeError:
            return False
    return isinstance(config, dict) and str(config.get("mode") or "").strip() == "action"


def _fill_ha_data(value: Any, variables: dict) -> Any:
    """Fill {placeholders} in the string values of a Home Assistant Data object (upstream #2778).

    Only strings are touched, inside nested dicts and lists too, so the object stays valid whatever
    a printer or file name contains. A placeholder the event has no variable for is left as written.
    """
    if isinstance(value, str):

        def _sub(match: re.Match) -> str:
            key = match.group(1)
            if key not in variables:
                return match.group(0)
            filled = variables[key]
            return "" if filled is None else str(filled)

        return _HA_PLACEHOLDER.sub(_sub, value)
    if isinstance(value, dict):
        return {k: _fill_ha_data(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill_ha_data(v, variables) for v in value]
    return value


class NotificationService:
    """Service for sending notifications through various providers."""

    def __init__(self):
        self._http_client: httpx.AsyncClient | None = None
        self._template_cache: dict[str, NotificationTemplate] = {}
        self._digest_scheduler_task: asyncio.Task | None = None
        self._last_digest_check: datetime | None = None  # the minute digests were last looked for
        # sha256 of a frame -> the name of its short-lived copy (see photo_link).
        self._photo_copies: dict[str, str] = {}

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create HTTP client."""
        if self._http_client is None or self._http_client.is_closed:
            # ⚠️ The connect timeout is deliberately far shorter than the
            # rest. A flat 30 s meant that when a site's internet went down,
            # every alarm spent a full 30 s inside ``connect`` — longer than
            # SQLite's 15 s ``busy_timeout`` — and any other task wanting to
            # write in that window failed with "database is locked". Reaching a
            # host either works in a couple of seconds or is not going to;
            # sending the BODY is the part that legitimately takes time, so
            # read/write keep the old 30 s and an image upload on a slow uplink
            # is unaffected.
            self._http_client = httpx.AsyncClient(
                timeout=httpx.Timeout(30.0, connect=5.0),
                headers={"User-Agent": _USER_AGENT},
            )
        return self._http_client

    async def close(self):
        """Close HTTP client."""
        if self._http_client and not self._http_client.is_closed:
            await self._http_client.aclose()

    def _is_in_quiet_hours(self, provider: NotificationProvider) -> bool:
        """Check if current time is within provider's quiet hours."""
        if not provider.quiet_hours_enabled:
            return False

        if not provider.quiet_hours_start or not provider.quiet_hours_end:
            return False

        try:
            now = datetime.now()
            current_time = now.hour * 60 + now.minute

            start_parts = provider.quiet_hours_start.split(":")
            end_parts = provider.quiet_hours_end.split(":")

            start_minutes = int(start_parts[0]) * 60 + int(start_parts[1])
            end_minutes = int(end_parts[0]) * 60 + int(end_parts[1])

            # Handle overnight quiet hours (e.g., 22:00 to 07:00)
            if start_minutes > end_minutes:
                # Quiet hours span midnight
                return current_time >= start_minutes or current_time < end_minutes
            else:
                # Same day quiet hours
                return start_minutes <= current_time < end_minutes
        except (ValueError, TypeError, AttributeError):
            logger.warning("Invalid quiet hours format for provider %s", provider.name)
            return False

    async def _get_template(self, db: AsyncSession, event_type: str) -> NotificationTemplate | None:
        """Get a notification template by event type.

        ⚠️ ``no_autoflush`` for the same reason as ``_get_providers_for_event``:
        this read runs before any provider is contacted, and must not be the
        thing that opens a write transaction on the caller's session.
        """
        # Check cache first
        if event_type in self._template_cache:
            return self._template_cache[event_type]

        with db.no_autoflush:
            result = await db.execute(select(NotificationTemplate).where(NotificationTemplate.event_type == event_type))
        template = result.scalar_one_or_none()

        if template:
            self._template_cache[event_type] = template

        return template

    def _render_template(self, template_str: str, variables: dict[str, Any]) -> str:
        """Render a template string with variables. Missing variables become empty.

        One pass over the TEMPLATE: a substituted value is never read as a template again. Replacing the
        variables one after another let a value's own "{title}" take another field's value and erased any
        "{word}" in it as an unknown placeholder -- harmless for a filename, a loss of text for a message an
        external app sent (spec external-app-messages-spec).
        """

        def substitute(match: re.Match) -> str:
            value = variables.get(match.group(1))
            return str(value) if value is not None else ""

        return re.sub(r"\{([a-z_]+)\}", substitute, template_str)

    async def _format_eta(self, seconds: int | None, db: AsyncSession) -> str:
        """Format ETA as wall-clock time, respecting user's time_format setting."""
        if not seconds or seconds <= 0:
            return "Unknown"

        from backend.app.api.routes.settings import get_setting

        eta_time = datetime.now() + timedelta(seconds=seconds)
        time_format = await get_setting(db, "time_format")

        if time_format == "12h":
            return eta_time.strftime("%I:%M %p").lstrip("0")
        # Default to 24h for "24h", "system", or unset
        return eta_time.strftime("%H:%M")

    async def _add_submitter(self, db: AsyncSession, variables: dict, archive_data: dict | None) -> None:
        """Set {submitted_by} / {submitted_by_email} from ``archive_data["created_by_id"]``.

        The person who sent the job. Empty strings when nobody is known, the account is gone or has
        no email. The email only while an administrator has turned on
        ``notification_submitter_email_enabled``: whoever may edit templates or providers cannot read
        people's emails, and could otherwise point a webhook at their own server to collect them. A
        failed read is logged and never stops the notification. ``no_autoflush`` for the reason
        ``_get_template`` gives.
        """
        # Empty unless filled below: a Home Assistant Data object keeps a placeholder with no
        # variable as written, so a known-empty value must still be a variable.
        variables["submitted_by"] = ""
        variables["submitted_by_email"] = ""
        user_id = archive_data.get("created_by_id") if archive_data else None
        if user_id is None:
            return
        from backend.app.models.settings import Settings
        from backend.app.models.user import User

        try:
            with db.no_autoflush:
                row = (await db.execute(select(User.username, User.email).where(User.id == user_id))).one_or_none()
                if row is None:
                    return
                variables["submitted_by"] = row.username
                if not row.email:
                    return
                consent = await db.scalar(
                    select(Settings.value).where(Settings.key == "notification_submitter_email_enabled")
                )
        except Exception as e:
            logger.warning("Could not read the submitter %s of a notification: %s", user_id, e)
            return
        if (consent or "").lower() == "true":
            variables["submitted_by_email"] = row.email

    def _format_duration(self, seconds: int | None) -> str:
        """Format duration in seconds to human-readable string."""
        if seconds is None:
            return "Unknown"
        hours = seconds // 3600
        minutes = (seconds % 3600) // 60
        if hours > 0:
            return f"{hours}h {minutes}m"
        return f"{minutes}m"

    def _clean_filename(self, filename: str) -> str:
        """Extract filename and remove file extensions."""
        import os

        # Strip path prefix (e.g., /data/Metadata/plate_5.gcode -> plate_5.gcode)
        filename = os.path.basename(filename)
        # Remove common extensions
        if filename.endswith(".gcode.3mf"):
            return filename[:-10]
        elif filename.endswith(".gcode"):
            return filename[:-6]
        elif filename.endswith(".3mf"):
            return filename[:-4]
        return filename

    async def _build_message_from_template(
        self, db: AsyncSession, event_type: str, variables: dict[str, Any]
    ) -> tuple[str, str]:
        """Build notification title and body from template."""
        # Add common variables
        variables["timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        variables["app_name"] = "BamDude"

        template = await self._get_template(db, event_type)
        if not template:
            # Fallback to simple message
            logger.warning("Template not found for event type: %s", event_type)
            return event_type.replace("_", " ").title(), str(variables)

        title = self._render_template(template.title_template, variables)
        body = self._render_template(template.body_template, variables)

        return title, body

    async def send_test_notification(
        self,
        provider_type: str,
        config: dict[str, Any],
        db: AsyncSession | None = None,
        *,
        provider_id: int | None = None,
    ) -> tuple[bool, str]:
        """Send a test notification to verify configuration.

        A saved Telegram provider owns its recipients through
        ``TelegramChat.provider_id``.  Testing it through the legacy
        ``config.chat_id`` path therefore cannot work after m180: the token is
        valid, but the provider config intentionally has no chat id.  Route
        saved providers through their active chats instead.  The unsaved
        configuration endpoint deliberately keeps the legacy path because it
        has no provider (and consequently no recipient set) yet.
        """
        if db:
            title, message = await self._build_message_from_template(db, "test", {})
        else:
            title = "BamDude Test"
            message = "This is a test notification. If you see this, notifications are working!"

        try:
            if provider_type == "callmebot":
                return await self._send_callmebot(config, f"{title}\n{message}")
            elif provider_type == "ntfy":
                return await self._send_ntfy(config, title, message)
            elif provider_type == "pushover":
                return await self._send_pushover(config, title, message)
            elif provider_type == "bark":
                return await self._send_bark(config, title, message)
            elif provider_type == "telegram":
                if provider_id is not None:
                    return await self._send_telegram_to_chats(
                        config,
                        f"*{title}*\n{message}",
                        event_type="test",
                        provider_id=provider_id,
                    )
                return await self._send_telegram(config, f"*{title}*\n{message}")
            elif provider_type == "email":
                return await self._send_email(config, title, message)
            elif provider_type == "discord":
                return await self._send_discord(config, title, message)
            elif provider_type == "webhook":
                return await self._send_webhook(config, title, message, event_type="test")
            elif provider_type == "homeassistant":
                answer = Delivery.of(await self._send_homeassistant(config, title, message, db=db))
                # A person asked whether it arrives: not sent is no success.
                return Delivery.own(answer.detail) if answer.outcome == "skipped" else answer
            elif provider_type == "signal":
                return await self._send_signal(config, title, message)
            elif provider_type == "gotify":
                return await self._send_gotify(config, title, message, event_type="test")
            elif provider_type == "notify":
                # The test notification carries no photo, for any channel.
                return await self._send_notify(config, title, message, image_url=None)
            else:
                return False, f"Unknown provider type: {provider_type}"
        except Exception as e:
            logger.warning("Error sending test notification via %s (%s)", provider_type, type(e).__name__)
            return False, safe_provider_message(str(e), provider_type, config)

    @credential_safe_sender("callmebot")
    async def _send_callmebot(self, config: dict, message: str) -> tuple[bool, str]:
        """Send notification via CallMeBot (WhatsApp)."""
        phone = config.get("phone", "").strip()
        apikey = config.get("apikey", "").strip()

        if not phone or not apikey:
            return False, "Phone number and API key are required"

        # URL encode the message
        encoded_message = quote(message)
        url = f"https://api.callmebot.com/whatsapp.php?phone={phone}&text={encoded_message}&apikey={apikey}"

        client = await self._get_client()
        response = await client.get(url)

        if response.status_code == 200:
            return True, "Message sent successfully"
        else:
            return (
                False,
                f"HTTP {response.status_code}: {safe_provider_message(response.text, 'callmebot', config)[:200]}",
            )

    @credential_safe_sender("ntfy")
    async def _send_ntfy(
        self,
        config: dict,
        title: str,
        message: str,
        image_data: bytes | None = None,
        event_type: str | None = None,
    ) -> tuple[bool, str]:
        """Send notification via ntfy."""
        server = ntfy_server(config)
        topic = config.get("topic", "").strip()
        auth_token = config.get("auth_token", "").strip()

        if not topic:
            return False, "Topic is required"

        # A self-hosted ntfy on the same box or LAN is the normal case, so the
        # LAN-service policy applies rather than a blanket private-address block.
        try:
            assert_safe_lan_service_url(server, label="ntfy server URL")
        except ValueError as exc:
            return False, str(exc)

        url = f"{server}/{topic}"
        # ntfy reads Title/Message from HTTP headers. httpx enforces ASCII
        # for str header values, but printer names and filenames can contain
        # non-ASCII characters (e.g. accented letters, CJK). Passing bytes
        # bypasses the ASCII check - ntfy handles UTF-8 headers correctly.
        headers: dict[str, str | bytes] = {"Title": title.encode("utf-8")}

        if auth_token:
            headers["Authorization"] = f"Bearer {auth_token}"

        # Per-event Priority header (#990). Only set when the user has
        # explicitly mapped this event to a 1-5 value; otherwise fall through
        # to the ntfy server's default so existing setups stay unchanged.
        priority = _event_priority_level(config, event_type)
        if priority is not None:
            headers["Priority"] = str(priority)

        client = await self._get_client()

        if image_data:
            # ntfy supports image attachments via multipart form-data.
            # HTTP headers cannot contain newlines, but ntfy interprets
            # literal \n (backslash-n) as newlines in the Message header.
            headers["Filename"] = "photo.jpg"
            headers["Message"] = message.replace("\n", "\\n").encode("utf-8")
            response = await client.put(url, content=image_data, headers=headers)

            if response.status_code == 400 and "attachments not allowed" in response.text:
                # Server has attachments disabled - retry without the image
                headers.pop("Filename", None)
                headers.pop("Message", None)
                response = await client.post(url, content=message.encode("utf-8"), headers=headers)
        else:
            response = await client.post(url, content=message.encode("utf-8"), headers=headers)

        if response.status_code in (200, 204):
            return True, "Message sent successfully"
        if _looks_like_cloudflare_challenge(response):
            return False, (
                f"HTTP {response.status_code} – ntfy server is behind a Cloudflare "
                "challenge. BamDude was served the JS challenge page instead of "
                "reaching ntfy. Cloudflare cannot be solved from a backend; add a "
                "Cloudflare security-skip rule for this hostname, disable Bot "
                "Fight Mode, or front the server with Cloudflare Access using a "
                "service token. (#1534)"
            )
        return False, f"HTTP {response.status_code}: {safe_provider_message(response.text, 'ntfy', config)[:200]}"

    @credential_safe_sender("pushover")
    async def _send_pushover(
        self, config: dict, title: str, message: str, image_data: bytes | None = None
    ) -> tuple[bool, str]:
        """Send notification via Pushover.

        Args:
            config: Provider configuration with user_key, app_token, priority, sound
            title: Notification title
            message: Notification body
            image_data: Optional JPEG image bytes to attach (max 2.5MB)
        """
        user_key = config.get("user_key", "").strip()
        app_token = config.get("app_token", "").strip()
        # The provider config round-trips as an untyped JSON blob and the modal
        # writes every field as a string even for type="number", so priority
        # really does arrive as "2" in production — coerce before comparing.
        try:
            priority = int(config.get("priority", 0))
        except (TypeError, ValueError):
            priority = 0

        if not user_key or not app_token:
            return False, "User key and app token are required"

        url = "https://api.pushover.net/1/messages.json"
        data = {
            "token": app_token,
            "user": user_key,
            "title": title,
            "message": message,
            "priority": priority,
        }

        # Emergency priority (2) keeps re-alerting until acknowledged, so Pushover
        # *requires* retry (how often, >= 30s) and expire (when to give up,
        # <= 10800s). Without them the API rejects the message outright. Only sent
        # at priority 2 — Pushover ignores them at every other priority.
        if priority == 2:
            try:
                retry = int(config.get("retry", 60))
            except (TypeError, ValueError):
                retry = 60
            try:
                expire = int(config.get("expire", 3600))
            except (TypeError, ValueError):
                expire = 3600
            data["retry"] = max(30, min(retry, 10800))
            data["expire"] = max(30, min(expire, 10800))

        # Notification sound (upstream #1637). Empty means "device default": omit the param so the
        # user's Pushover app plays whatever sound it is set to. Any name is passed through as is, so a
        # custom sound uploaded to the user's Pushover account works as well as the built-in ones.
        sound = str(config.get("sound") or "").strip()
        if sound:
            data["sound"] = sound

        client = await self._get_client()

        if image_data:
            # Pushover supports image attachments via multipart form-data
            files = {"attachment": ("photo.jpg", image_data, "image/jpeg")}
            response = await client.post(url, data=data, files=files)
        else:
            response = await client.post(url, data=data)

        if response.status_code == 200:
            return True, "Message sent successfully"
        else:
            try:
                error_data = response.json()
                errors = error_data.get("errors", [])
                return False, f"Pushover error: {', '.join(errors)}"
            except Exception:
                return (
                    False,
                    f"HTTP {response.status_code}: {safe_provider_message(response.text, 'pushover', config)[:200]}",
                )

    @credential_safe_sender("bark")
    async def _send_bark(
        self, config: dict, title: str, message: str, image_url: str | None = None
    ) -> tuple[bool, str]:
        """Send notification via Bark, the account-free iOS push service (upstream Bambuddy #1495).

        POSTs JSON to ``{server}/push``. Defaults to the official ``api.day.app``
        relay; pointing ``server`` at a self-hosted ``bark-server`` is the other
        supported shape, which is why the URL goes through the LAN-service policy
        rather than a blanket private-address block (same as ntfy).

        The reason this provider earns its keep next to ntfy and Pushover is
        ``level="critical"``: iOS delivers it through Silent mode and Focus, so a
        printer that stops at 03:00 can actually wake somebody.
        """
        server = (config.get("server") or "https://api.day.app").strip().rstrip("/")
        device_key = (config.get("device_key") or "").strip()

        if not device_key:
            return False, "Device key is required"

        try:
            assert_safe_lan_service_url(server, label="Bark server URL")
        except ValueError as exc:
            return False, str(exc)

        payload: dict[str, Any] = {
            "device_key": device_key,
            "title": title,
            "body": message,
        }
        group = (config.get("group") or "").strip()
        if group:
            payload["group"] = group
        sound = (config.get("sound") or "").strip()
        if sound:
            payload["sound"] = sound
        # An unrecognised level is dropped, not forwarded: bark-server rejects
        # the whole push on an unknown value, so passing it through would trade
        # a missing sound for a missing notification.
        level = (config.get("level") or "").strip()
        if level in _BARK_INTERRUPTION_LEVELS:
            payload["level"] = level
        if image_url:
            # The closest Bark has to a photo: shown as the notification's icon.
            payload["icon"] = image_url

        client = await self._get_client()
        response = await client.post(f"{server}/push", json=payload)

        if response.status_code == 200:
            # bark-server reports some failures inside an HTTP 200 body
            # ({"code": 400, "message": ...}), so the status alone is not the
            # outcome. A body that isn't JSON at all is left to the status.
            try:
                body = response.json()
            except ValueError:
                body = None
            if isinstance(body, dict) and body.get("code") not in (200, None):
                return (
                    False,
                    f"Bark error {body.get('code')}: {safe_provider_message(str(body.get('message')), 'bark', config)[:200]}",
                )
            return True, "Message sent successfully"
        if _looks_like_cloudflare_challenge(response):
            # A self-hosted bark-server behind a Cloudflare Tunnel hits exactly
            # the same wall ntfy did (#1534) — say so instead of dumping HTML.
            return False, (
                f"HTTP {response.status_code} – the Bark server is behind a Cloudflare "
                "challenge, which cannot be solved from a backend. Add a security-skip "
                "rule for this hostname or front it with Cloudflare Access."
            )
        return False, f"HTTP {response.status_code}: {safe_provider_message(response.text, 'bark', config)[:200]}"

    @credential_safe_sender("notify")
    async def _send_notify(
        self,
        config: dict,
        title: str,
        message: str,
        image_url: str | None = None,
        event_type: str | None = None,
        printer_id: int | None = None,
    ) -> tuple[bool, str]:
        """Ordinary Notify! alerts use the existing event, digest and quiet-hours rules (upstream Bambuddy #3265)."""
        try:
            device_id, token = notify_credentials(config)
            client = NotifyClient(await self._get_client())
            group_type = str(config.get("group_type") or "").strip()
            if not group_type:
                group_type = f"bamdude-printer-{printer_id}" if printer_id is not None else "bamdude"
            await client.send_notification(
                device_id,
                token,
                title=title,
                text=message,
                group_type=group_type,
                icon_url=config.get("icon_url"),
                image_url=image_url,
                time_sensitive=config.get("time_sensitive") is True
                and event_type in {"print_failed", "print_stopped", "printer_error", "ai_failure_detection"},
            )
            return True, "Message sent successfully"
        except NotifyError as exc:
            return False, str(exc)

    @credential_safe_sender("gotify")
    async def _send_gotify(
        self,
        config: dict,
        title: str,
        message: str,
        event_type: str | None = None,
        image_url: str | None = None,
    ) -> tuple[bool, str]:
        """Send notification via a self-hosted Gotify server (upstream Bambuddy #2743).

        POSTs JSON to ``{server}/message`` with the application token in the
        ``X-Gotify-Key`` header, so the token never ends up in a URL or a log line.
        Gotify takes no uploads: a photo goes in as a URL its Android app fetches
        itself. A Gotify server on the same box or LAN is the normal case, so the
        URL goes through the LAN-service policy, like ntfy and Bark.
        """
        server = gotify_server(config)
        app_token = (config.get("app_token") or "").strip()

        if not server or not app_token:
            return False, "Server URL and app token are required"

        try:
            assert_safe_lan_service_url(server, label="Gotify server URL")
        except ValueError as exc:
            return False, str(exc)

        # Events without a mapped level go out at Gotify's middle band (5), the
        # "Default" the dialog shows for them -- sound on, no pop-up.
        level = _event_priority_level(config, event_type) or 3
        payload: dict[str, Any] = {
            "title": title,
            "message": message,
            "priority": _GOTIFY_PRIORITY_BY_LEVEL[level],
        }
        if image_url:
            payload["extras"] = {"client::notification": {"bigImageUrl": image_url}}

        client = await self._get_client()
        response = await client.post(f"{server}/message", json=payload, headers={"X-Gotify-Key": app_token})

        if response.status_code == 200:
            return True, "Message sent successfully"
        return False, f"HTTP {response.status_code}: {safe_provider_message(response.text, 'gotify', config)[:200]}"

    @staticmethod
    def _passes_progress_floor(effective_floor: int, estimated_minutes: float | None) -> bool:
        """#28: does a progress milestone clear a duration floor?

        A floor of 0 (or less) means "always send"; an unknown duration
        estimate fails open — a notification sent to somebody who set a floor
        is a smaller wrong than one guessed away.
        """
        return effective_floor <= 0 or estimated_minutes is None or estimated_minutes >= effective_floor

    @credential_safe_sender("telegram")
    async def _send_telegram_to_chats(
        self,
        config: dict,
        message: str,
        db: AsyncSession | None = None,
        image_data: bytes | None = None,
        event_type: str = "unknown",
        printer_id: int | None = None,
        extra_data: dict | None = None,
        chat_filter: Callable[[Any], bool] | None = None,
        *,
        provider_id: int,
    ) -> tuple[bool, str]:
        """Send Telegram notification to this provider's active chats subscribed to this event.

        ``provider_id`` is the bot: a chat belongs to the provider row whose
        bot it wrote to (m180), and this provider's token can reach no other
        — Telegram answers "chat not found" for a chat that never started
        it. ``chat_filter`` lets an event apply per-chat criteria beyond
        ``notify_events`` — today the progress-milestone duration floor (#28),
        which is per chat because that is telegram's whole authority model.
        """
        bot_token = config.get("bot_token", "").strip()
        if not bot_token:
            return False, "Bot token is required"

        from sqlalchemy import select

        from backend.app.core.database import async_session
        from backend.app.models.telegram_chat import TelegramChat

        try:
            async with async_session() as session:
                result = await session.execute(
                    select(TelegramChat).where(
                        TelegramChat.is_active == True,  # noqa: E712
                        TelegramChat.provider_id == provider_id,
                    )
                )
                chats = result.scalars().all()
                if event_type != "test":
                    # N62 D4: each chat's printers — its list ∩ its group's reach. A test goes to
                    # every chat (below) and asks no scope.
                    from backend.app.core.printer_scope import load_chat_scope

                    for chat in chats:
                        await load_chat_scope(session, chat)
        except Exception as e:
            return Delivery.own(f"Failed to query Telegram chats: {e}")

        if not chats:
            return Delivery.own("No active Telegram chats configured")

        # A test checks delivery to every active chat of this bot; it is not a
        # production event and must not depend on the chat's subscriptions,
        # printer scope, quiet hours, or duration floor.  Real notifications
        # still apply all of those filters below.
        if event_type == "test":
            target_chats = chats
        else:
            # Filter chats subscribed to this event, inside their printer
            # scope (m157 — NULL scope = every printer, unattributed events
            # pass for all), plus the event's own per-chat criteria, when it
            # brought any.
            target_chats = [
                c
                for c in chats
                if c.should_notify(event_type)
                and c.allows_printer(printer_id)
                and (chat_filter is None or chat_filter(c))
            ]
        if not target_chats:
            return Delivery.skipped(f"No chats subscribed to {event_type}")

        return await self._fan_out_to_chats(
            config,
            [(chat, [message]) for chat in target_chats],
            noun="message",
            provider_id=provider_id,
            image_data=image_data,
            event_type=event_type,
            printer_id=printer_id,
            extra_data=extra_data,
        )

    async def _fan_out_to_chats(
        self,
        config: dict,
        targets: list[tuple[Any, list[str]]],
        *,
        noun: str,
        provider_id: int,
        summaries: dict | None = None,
        **send,
    ) -> Delivery:
        """Send each chat its texts and say what became of them, chat by chat.

        Every chat is tried on its own: a group Telegram slows down, or one answer that came too late,
        must not cost the others their message. Only two answers make the rest pointless - no connection
        at all and a refused token - and the chats not tried then did not get the message either.

        Several texts are one long digest: a chat that did not get one of them did not get the digest, and is
        sent no more of it.

        What it comes to is the channel's trouble or the chats', never both: once a chat got the message,
        or Telegram answered about one of them, the bot itself works.
        """
        answers: list[ChatDelivery] = []
        abouts: set[str] = set()
        stopped: Delivery | None = None
        for chat, texts in targets:
            answer = stopped
            if answer is None:
                options = send
                if summaries and chat.id in summaries:
                    options = {"event_type": "daily_digest", "extra_data": {"keyboard": summaries[chat.id]}}
                answer = await self._send_in_turn(
                    texts,
                    lambda text, chat_id=str(chat.chat_id), options=options: self._send_telegram(
                        config, text, chat_id=chat_id, provider_id=provider_id, **options
                    ),
                )
                if not answer.success:
                    abouts.add(answer.about)
                    if answer.cause == "unreachable" or answer.about == "token":
                        stopped = answer
            answers.append(
                ChatDelivery(
                    row_id=chat.id,
                    chat_id=chat.chat_id,
                    label=chat.label or str(chat.chat_id),
                    ok=answer.success,
                    reason="" if answer.success else answer.reason,
                    cause=None if answer.success else answer.cause,
                )
            )

        missed = [chat for chat in answers if not chat.ok]
        errors = "; ".join(f"{chat.label}: {chat.reason}" for chat in missed)
        sent = len(answers) - len(missed)
        if not missed:
            return Delivery(True, f"Sent {noun} to {sent} chat(s)", chats=tuple(answers))
        if sent:
            detail = f"Sent {noun} to {sent}/{len(answers)} chats. Errors: {errors}"
            return Delivery(True, detail, reason=errors, chats=tuple(answers))
        outcome = "chats_refused" if "chat" in abouts else "token_refused" if "token" in abouts else "failed"
        return Delivery(
            False,
            f"Failed to send {noun} to all chats: {errors}",
            outcome=outcome,
            cause=missed[0].cause,
            reason=missed[0].reason,
            chats=tuple(answers),
        )

    @staticmethod
    async def _send_in_turn(messages: list, send: Callable[[Any], Any]) -> Delivery:
        """Send the messages of one digest one after another; the first that does not go is the answer."""
        for number, message in enumerate(messages):
            if number:
                await asyncio.sleep(_pause_between(len(messages)))
            answer = Delivery.of(await send(message))
            if not answer.success:
                break
        return answer

    @credential_safe_sender("telegram")
    async def _send_telegram_digest_to_chats(
        self,
        config: dict,
        title: str,
        body: str,
        *,
        provider_id: int,
        entries: list | None = None,
        now: datetime | None = None,
    ) -> tuple[bool, str]:
        """Fan-out a daily digest body to every active TelegramChat of this
        provider (the bot it wrote to, m180) that opted into
        ``daily_digest=True``. Bypasses ``notify_events`` and
        ``quiet_hours_*`` — the daily digest is its own opt-in channel,
        not a per-event notification, so it shouldn't be filtered through
        ``should_notify(event_type)``.

        Pre-refactor ``send_digest`` routed telegram digests through
        ``_send_to_provider`` with ``event_type='unknown'``, which the
        per-event filter rejected for every chat — meaning the digest
        queue filled up but no chat ever received the digest. This
        method fixes that.

        ``entries`` (N62 acceptance A04): the queued events themselves — then each chat gets the
        digest of the events of the printers it reaches (its list ∩ its group's reach) and the
        events of no printer. Only production reports can go out without events. Without ``entries`` every
        chat gets ``title`` / ``body`` as given. A digest too long for one message goes out in several.
        """
        bot_token = config.get("bot_token", "").strip()
        if not bot_token:
            return False, "Bot token is required"

        from sqlalchemy import select

        from backend.app.core.database import async_session
        from backend.app.models.telegram_chat import TelegramChat

        try:
            async with async_session() as session:
                result = await session.execute(
                    select(TelegramChat).where(
                        TelegramChat.is_active.is_(True),
                        TelegramChat.daily_digest.is_(True),
                        TelegramChat.provider_id == provider_id,
                    )
                )
                chats = result.scalars().all()
                if entries is not None:
                    from backend.app.core.printer_scope import load_chat_scope

                    for chat in chats:
                        await load_chat_scope(session, chat)
        except Exception as e:
            return Delivery.own(f"Failed to query Telegram chats: {e}")

        if not chats:
            return Delivery.skipped("No chats opted into daily digest")

        from backend.app.i18n import get_language
        from backend.app.services import telegram_digest

        messages: dict[int, list[str]] = {}
        summaries = {}
        moment = now or datetime.now(timezone.utc).replace(tzinfo=None)
        for chat in chats:
            if entries is None:
                messages[chat.id] = [f"*{title}*\n{body}"]
                continue
            own = [entry for entry in entries if chat.allows_printer(entry.printer_id)]
            if not own and chat.digest_format != "production":
                continue
            parts = digest_messages(own, moment, limit=MESSAGE_LIMIT["telegram"]) if own else []
            if chat.digest_format in ("production", "compact"):
                try:
                    text, keyboard = await telegram_digest.summary(chat, own, parts, await get_language(), moment)
                    if text:
                        messages[chat.id] = [text]
                        summaries[chat.id] = keyboard
                        continue
                except Exception as exc:
                    # One unavailable report must not prevent this or the other chats receiving their events.
                    logger.warning("Telegram digest summary unavailable (%s)", type(exc).__name__)
            if parts:
                messages[chat.id] = [f"*{chat_title}*\n{chat_body}" for chat_title, chat_body in parts]
        chats = [chat for chat in chats if chat.id in messages]
        if not chats:
            return Delivery.skipped("No digest events for the chats' printers")

        return await self._fan_out_to_chats(
            config,
            [(chat, messages[chat.id]) for chat in chats],
            noun="digest",
            provider_id=provider_id,
            summaries=summaries,
        )

    @staticmethod
    async def _has_telegram_digest_subscribers(provider_id: int) -> bool:
        """True iff at least one of THIS provider's active chats opted into the daily digest.

        Used by ``_send_to_providers`` to skip the digest queue write when
        no chat subscribed — keeps ``notification_digest_queue`` from
        accumulating rows that would never be delivered to anyone. Per
        provider, like the fan-out it stands in for (m180): a chat belongs
        to one bot, and another bot's digest chats are not this one's.
        """
        from sqlalchemy import select

        from backend.app.core.database import async_session
        from backend.app.models.telegram_chat import TelegramChat

        try:
            async with async_session() as session:
                row = (
                    await session.execute(
                        select(TelegramChat.id)
                        .where(
                            TelegramChat.is_active.is_(True),
                            TelegramChat.daily_digest.is_(True),
                            TelegramChat.provider_id == provider_id,
                        )
                        .limit(1)
                    )
                ).first()
                return row is not None
        except Exception:
            # Conservative: if the lookup fails we still queue, so the
            # digest mechanism behaves like before for non-telegram paths.
            return True

    @credential_safe_sender("telegram")
    async def _send_telegram(
        self,
        config: dict,
        message: str,
        chat_id: str = "",
        image_data: bytes | None = None,
        event_type: str = "unknown",
        printer_id: int | None = None,
        extra_data: dict | None = None,
        provider_id: int | None = None,
    ) -> tuple[bool, str]:
        """Send notification to a single Telegram chat (aiogram or httpx fallback).

        ``provider_id`` names the bot: a chat belongs to one provider (m180),
        and that provider's bot is the only one that can reach it. When that
        bot is running its aiogram session carries the message — inline
        keyboard included — and the direct HTTP route is the fallback for
        everything else (the bot not running, a token whose bot failed to
        start, an aiogram send that did not confirm).
        """
        bot_token = config.get("bot_token", "").strip()
        if not chat_id:
            chat_id = config.get("chat_id", "").strip()

        if not bot_token or not chat_id:
            return False, "Bot token and chat ID are required"

        # Try this provider's own aiogram bot first, when it is running
        from backend.app.services.telegram_bot import get_bot, send_message, send_photo

        summary = event_type == "daily_digest"
        keyboard = (extra_data or {}).get("keyboard") if summary else None
        aiogram_bot = get_bot(provider_id) if provider_id is not None else None
        if aiogram_bot is not None:
            try:
                # Bot uses MarkdownV2 - escape dynamic content, keep bold markers
                from backend.app.i18n import escape_md

                # Templates use Markdown v1 bold (*text*) - convert to MarkdownV2:
                # split on *, escape the parts, reassemble with *
                parts = message.split("*")
                md2_message = ""
                for i, part in enumerate(parts):
                    md2_message += escape_md(part) if i % 2 == 0 else f"*{escape_md(part)}*"

                # Build inline keyboard for actionable notifications
                extra_data = await self._with_archive_identity(event_type, extra_data)
                reply_markup = await self._build_telegram_actions(
                    event_type,
                    printer_id,
                    int(chat_id),
                    extra_data,
                )
                # A completion or reminder message is remembered by the id Telegram
                # gives it, so a reaction on it finds its print (``telegram_outcome_messages``).
                sent_kwargs = {}
                if summary:
                    # Plain text on both transports. Printer and order names are user input.
                    sent_kwargs["parse_mode"] = None
                    md2_message, reply_markup = message, keyboard
                outcome_identity = (extra_data or {}).get("archive_identity")
                if event_type in ("print_complete", "print_outcome_unchecked") and outcome_identity:
                    from backend.app.services import telegram_outcome_messages

                    outcome_archive_id = int(extra_data["archive_id"])

                    def _remember(bot, sent, _chat=int(chat_id)) -> None:
                        telegram_outcome_messages.remember(
                            bot.id, _chat, sent.message_id, outcome_archive_id, outcome_identity
                        )

                    sent_kwargs["on_sent"] = _remember

                # Keyboard construction awaited DB work: a restart may have
                # swapped the registry meanwhile. Check immediately before the
                # helper captures its bot, with no intervening await.
                live_bot = get_bot(provider_id)
                if live_bot is None or getattr(live_bot, "token", None) != bot_token:
                    ok = False
                elif image_data:
                    ok = await send_photo(
                        provider_id, chat_id, image_data, caption=md2_message, reply_markup=reply_markup, **sent_kwargs
                    )
                else:
                    ok = await send_message(provider_id, chat_id, md2_message, reply_markup=reply_markup, **sent_kwargs)
                if ok:
                    return True, "Message sent successfully"
                # The helpers swallow their own exception and answer ``False``
                # — and so does a bot whose session was closed between the
                # registry lookup above and the send (a restart in flight). The
                # message is not lost for that: it goes the direct way, on the
                # provider's own token, exactly as it would had the bot not
                # been running. The inline keyboard is the one thing the
                # fallback omits for instant events. Digest buttons work on both.
                # A duplicate is the one thing the fallback can
                # do — a network error raised AFTER Telegram accepted the
                # request reads as ``False`` too — and for an alarm channel a
                # rare double beats a silent loss.
                logger.warning("aiogram send did not confirm delivery, falling back to httpx")
            except Exception as e:
                logger.warning(
                    "aiogram send failed, falling back to httpx: %s", safe_provider_message(str(e), "telegram", config)
                )

        # Fallback to direct httpx (different token or bot not running)
        if not summary and "\n" in message:
            title_part, body_part = message.split("\n", 1)
            body_part = body_part.replace("_", "\\_")
            message = f"{title_part}\n{body_part}"

        client = await self._get_client()

        if image_data:
            url = f"https://api.telegram.org/bot{bot_token}/sendPhoto"
            response = await client.post(
                url,
                data={"chat_id": chat_id, "caption": message, "parse_mode": "Markdown"},
                files={"photo": ("photo.jpg", image_data, "image/jpeg")},
            )
        else:
            url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            data = {
                "chat_id": chat_id,
                "text": message,
                "parse_mode": "Markdown",
            }
            if summary:
                data.pop("parse_mode")
                if keyboard:
                    data["reply_markup"] = keyboard.model_dump(exclude_none=True)
            response = await client.post(url, json=data)

        if response.status_code == 200:
            result = response.json()
            if result.get("ok"):
                return True, "Message sent successfully"
            else:
                return False, f"Telegram error: {result.get('description', 'Unknown error')}"
        else:
            return Delivery(
                False,
                f"HTTP {response.status_code}: {safe_provider_message(response.text, 'telegram', config)[:200]}",
                about=_TELEGRAM_ANSWER_ABOUT.get(response.status_code, "service"),
            )

    @credential_safe_sender("email")
    async def _send_email(
        self,
        config: dict,
        subject: str,
        body: str,
        image_data: bytes | None = None,
        finish_photo_url: str | None = None,
    ) -> tuple[bool, str]:
        """Send notification via email (SMTP).

        Inline finish-photo embed is opt-in via the template: when the rendered
        ``body`` contains the substituted ``{finish_photo_url}`` value AND the
        finish-photo bytes are present, the message is built as
        ``multipart/related`` wrapping a ``multipart/alternative`` (plain + HTML)
        plus an inline ``MIMEImage`` with ``Content-ID: <bambuddy-finish-photo>``.
        The HTML part replaces the URL with ``<img src="cid:...">``; the plain-
        text part keeps the URL as a clickable link. When the template doesn't
        reference ``{finish_photo_url}`` (or image bytes aren't available), the
        original single-part text shape is used — no attachment, no surprise
        inline image (#1792).
        """
        smtp_server = config.get("smtp_server", "").strip()
        smtp_port = int(config.get("smtp_port", 587))
        username = config.get("username", "").strip()
        password = config.get("password", "").strip()
        from_email = config.get("from_email", "").strip()
        to_email = config.get("to_email", "").strip()
        # Security: "starttls" (port 587), "ssl" (port 465), "none" (port 25)
        security = config.get("security", "starttls")
        # Authentication: "true" or "false"
        auth_enabled = email_auth_enabled(config)

        if not all([smtp_server, from_email, to_email]):
            return False, "SMTP server, from email, and to email are required"

        if auth_enabled and not all([username, password]):
            return False, "Username and password are required when authentication is enabled"

        # Template-driven: only inline-embed when the user's template explicitly
        # referenced {finish_photo_url} (so the URL appears in the rendered body)
        # AND the photo bytes are available. Falls back to text-only otherwise.
        inline_photo = bool(image_data and finish_photo_url and finish_photo_url in body)

        try:
            if inline_photo:
                # multipart/related → (multipart/alternative → text, html) + inline image
                msg = MIMEMultipart("related")
                msg["From"] = from_email
                msg["To"] = to_email
                msg["Subject"] = f"[BamDude] {subject}"

                alt = MIMEMultipart("alternative")
                alt.attach(MIMEText(body, "plain"))
                # Build HTML body: escape the rendered body, then swap the
                # escaped URL substring for an inline <img> referencing the
                # MIMEImage we attach below. Done AFTER escape so the cid: URL
                # we inject isn't re-escaped.
                escaped_body = html.escape(body).replace("\n", "<br>\n")
                escaped_url = html.escape(finish_photo_url)
                img_tag = (
                    '<img src="cid:bambuddy-finish-photo" '
                    'alt="Printer camera snapshot" '
                    'style="max-width:100%;height:auto;border:1px solid #ddd;border-radius:4px;">'
                )
                html_body = f"<html><body><p>{escaped_body.replace(escaped_url, img_tag)}</p></body></html>"
                alt.attach(MIMEText(html_body, "html"))
                msg.attach(alt)

                img = MIMEImage(image_data, _subtype="jpeg")
                # Angle-bracketed Content-ID per RFC 2392, referenced from HTML
                # without the brackets via ``cid:bambuddy-finish-photo``.
                img.add_header("Content-ID", "<bambuddy-finish-photo>")
                img.add_header("Content-Disposition", "inline", filename="finish-photo.jpg")
                msg.attach(img)
            else:
                msg = MIMEMultipart()
                msg["From"] = from_email
                msg["To"] = to_email
                msg["Subject"] = f"[BamDude] {subject}"
                msg.attach(MIMEText(body, "plain"))

            # smtplib is synchronous and blocking: a wedged / greylisting /
            # firewall-dropped relay leaves recv() stuck. Two problems, two fixes
            # (#2572):
            #   1. No timeout — smtplib defaults to the global socket timeout,
            #      which this app never sets, so a stuck relay blocks forever.
            #      Pass an explicit timeout to every connect.
            #   2. Run on the event loop — a stuck (or merely slow) send freezes
            #      every other coroutine, including a DB session a caller is
            #      holding open across this notification. Offload to a worker
            #      thread so the loop stays live and the connection releases on
            #      schedule.
            smtp_timeout = 30.0
            from backend.app.services.email_service import add_required_headers

            add_required_headers(msg, from_email)
            msg_str = msg.as_string()

            def _blocking_send() -> None:
                if security == "ssl":
                    # Direct SSL connection (typically port 465)
                    server = smtplib.SMTP_SSL(smtp_server, smtp_port, timeout=smtp_timeout)
                elif security == "starttls":
                    # STARTTLS upgrade (typically port 587)
                    server = smtplib.SMTP(smtp_server, smtp_port, timeout=smtp_timeout)
                    server.starttls()
                else:
                    # No encryption (typically port 25) - use with caution
                    server = smtplib.SMTP(smtp_server, smtp_port, timeout=smtp_timeout)
                try:
                    if auth_enabled:
                        server.login(username, password)
                    server.sendmail(from_email, to_email, msg_str)
                finally:
                    # quit() in finally so a send error doesn't leak the socket.
                    try:
                        server.quit()
                    except Exception:  # noqa: BLE001 — closing a broken connection is best-effort
                        pass

            await asyncio.to_thread(_blocking_send)

            return True, "Email sent successfully"
        except smtplib.SMTPAuthenticationError:
            return False, "SMTP authentication failed - check username/password"
        except smtplib.SMTPException as e:
            return False, f"SMTP error: {str(e)}"
        except Exception as e:
            return Delivery.from_exception(e)

    @credential_safe_sender("discord")
    async def _send_discord(
        self, config: dict, title: str, message: str, image_data: bytes | None = None
    ) -> tuple[bool, str]:
        """Send notification via Discord webhook."""
        webhook_url = config.get("webhook_url", "").strip()

        if not webhook_url:
            return False, "Webhook URL is required"

        # Discord's "Copy Webhook URL" button emits the legacy discordapp.com
        # host alongside the canonical discord.com — both hostnames are
        # operational on Discord's side and serve the same webhooks. Accept
        # either prefix; the guard itself stays to catch the
        # paste-the-wrong-URL-into-the-Discord-field mistake. Upstream
        # Bambuddy #1363 / commit 5e88ce13.
        if not (
            webhook_url.startswith("https://discord.com/api/webhooks/")
            or webhook_url.startswith("https://discordapp.com/api/webhooks/")
        ):
            return False, "Invalid Discord webhook URL"

        # Discord embed format for nicer messages
        embed = {
            "title": title,
            "description": message,
            "color": 0x00AE42,  # Bambu green
        }

        client = await self._get_client()

        if image_data:
            # Attach image via multipart form-data and reference in embed
            embed["image"] = {"url": "attachment://photo.jpg"}
            payload = {"embeds": [embed]}
            response = await client.post(
                webhook_url,
                data={"payload_json": json.dumps(payload)},
                files={"files[0]": ("photo.jpg", image_data, "image/jpeg")},
            )
        else:
            response = await client.post(webhook_url, json={"embeds": [embed]})

        if response.status_code in (200, 204):
            return True, "Message sent successfully"
        else:
            return (
                False,
                f"HTTP {response.status_code}: {safe_provider_message(response.text, 'discord', config)[:200]}",
            )

    @credential_safe_sender("webhook")
    async def _send_webhook(
        self,
        config: dict,
        title: str,
        message: str,
        image_data: bytes | None = None,
        event_type: str = "unknown",
        variables: dict[str, Any] | None = None,
        image_url: str | None = None,
    ) -> tuple[bool, str]:
        """Send notification via generic webhook (POST JSON).

        Supports two payload formats:
        - generic: Custom field names with timestamp/source metadata + structured event data
        - slack: Slack/Mattermost compatible format (just {"text": "..."})
        """
        webhook_url = config.get("webhook_url", "").strip()
        auth_header = config.get("auth_header", "").strip()

        # Same reasoning as ntfy: a webhook receiver is routinely something the
        # operator runs themselves, so loopback and RFC-1918 stay valid targets
        # while cloud-metadata endpoints and numeric-encoded hosts do not.
        if webhook_url:
            try:
                assert_safe_lan_service_url(webhook_url, label="Webhook URL")
            except ValueError as exc:
                return False, str(exc)
        payload_format = config.get("payload_format", "generic").strip()

        if not webhook_url:
            return False, "Webhook URL is required"

        # Build payload based on format
        if payload_format == "slack":
            # Slack/Mattermost format - just text field
            data = {"text": f"*{title}*\n{message}"}
            if image_url:
                # Slack and Mattermost fetch the picture themselves.
                data["attachments"] = [{"fallback": title, "image_url": image_url}]
        else:
            # Generic format with custom field names
            custom_field_title = config.get("field_title", "title").strip() or "title"
            custom_field_message = config.get("field_message", "message").strip() or "message"
            data: dict[str, Any] = {
                custom_field_title: title,
                custom_field_message: message,
                "event": event_type,
                "timestamp": datetime.now().isoformat(),
                "source": "BamDude",
            }
            # Merge event-specific variables as top-level fields
            if variables:
                for key, value in variables.items():
                    if key not in data:
                        data[key] = value

        # Attach base64-encoded image when available (generic format only)
        if image_data and payload_format != "slack":
            import base64

            data["image"] = base64.b64encode(image_data).decode("ascii")

        headers = {"Content-Type": "application/json"}
        if auth_header:
            # Support "Bearer token" or just "token" format
            if " " in auth_header:
                headers["Authorization"] = auth_header
            else:
                headers["Authorization"] = f"Bearer {auth_header}"

        client = await self._get_client()
        try:
            response = await client.post(webhook_url, json=data, headers=headers)

            if response.status_code in (200, 201, 202, 204):
                return True, "Webhook delivered successfully"
            else:
                return (
                    False,
                    f"HTTP {response.status_code}: {safe_provider_message(response.text, 'webhook', config)[:200]}",
                )
        except Exception as e:
            return Delivery.from_exception(e)

    @credential_safe_sender("signal")
    async def _send_signal(
        self,
        config: dict,
        title: str,
        message: str,
        image_data: bytes | None = None,
    ) -> tuple[bool, str]:
        """Send notification via a self-hosted signal-cli-rest-api instance.

        signal-cli-rest-api's /v2/send cannot mix individual recipient numbers
        and a group ID in the same request, so recipient_type picks one shape
        or the other rather than accepting one generic recipients list.
        """
        server = config.get("server", "").strip().rstrip("/")
        # signal-cli-rest-api's own docs/Postman collections show the full
        # /v2/send (or legacy /v1/send) endpoint, so pasting that whole URL
        # here is the natural mistake - normalise it back to the base URL
        # rather than doubling the path onto a 404.
        for suffix in ("/v2/send", "/v1/send"):
            if server.lower().endswith(suffix):
                server = server[: -len(suffix)]
                break
        sender_number = config.get("sender_number", "").strip()
        recipient_type = config.get("recipient_type", "numbers").strip()
        auth_header = config.get("auth_header", "").strip()

        if not server or not sender_number:
            return False, "Signal API URL and sender number are required"

        # Same reasoning as ntfy/webhook: signal-cli-rest-api is routinely
        # self-hosted on the same box or LAN, so the LAN-service policy
        # applies rather than a blanket private-address block.
        try:
            assert_safe_lan_service_url(server, label="Signal API URL")
        except ValueError as exc:
            return False, str(exc)

        if recipient_type == "group":
            group_id = config.get("group_id", "").strip()
            if not group_id:
                return False, "Group ID is required"
            recipients = [group_id if group_id.startswith("group.") else f"group.{group_id}"]
        else:
            recipients = [n.strip() for n in config.get("numbers", "").split(",") if n.strip()]
            if not recipients:
                return False, "At least one recipient number is required"

        payload: dict[str, Any] = {
            "message": f"{title}\n{message}",
            "number": sender_number,
            "recipients": recipients,
        }

        if image_data:
            import base64

            payload["base64_attachments"] = [base64.b64encode(image_data).decode("ascii")]

        headers = {"Content-Type": "application/json"}
        if auth_header:
            # Support "Bearer token" or just "token" format
            if " " in auth_header:
                headers["Authorization"] = auth_header
            else:
                headers["Authorization"] = f"Bearer {auth_header}"

        client = await self._get_client()
        try:
            response = await client.post(f"{server}/v2/send", json=payload, headers=headers)

            if response.status_code in (200, 201, 202, 204):
                return True, "Message sent successfully"
            else:
                return (
                    False,
                    f"HTTP {response.status_code}: {safe_provider_message(response.text, 'signal', config)[:200]}",
                )
        except Exception as e:
            return Delivery.from_exception(e)

    @credential_safe_sender("homeassistant")
    async def _send_homeassistant(
        self,
        config: dict,
        title: str,
        message: str,
        db: AsyncSession | None = None,
        image_url: str | None = None,
        variables: dict | None = None,
    ) -> tuple[bool, str]:
        """Send notification via Home Assistant.

        Uses the globally configured HA URL/token from settings.
        Defaults to persistent_notification/create, but supports
        custom services via config["service"] (e.g. notify.mobile_app_myphone).

        The integration's switch stops it: BamDude then sends nothing there, as it reads no sensor and switches
        no plug.

        With config["mode"] == "action" (upstream #2778) the Data object is the whole request body, so
        non-notify services (light.turn_off, script.turn_on, ...) pass HA's schema check. *variables*
        fill {placeholders} in the Data field's string values in both modes.
        """
        # Get HA connection settings from global config
        ha_url = ""
        ha_token = ""

        if db:
            from backend.app.api.routes.settings import get_homeassistant_settings

            try:
                ha_settings = await get_homeassistant_settings(db)
                if not ha_settings.get("ha_enabled"):
                    return Delivery.skipped(
                        "The Home Assistant integration is turned off. "
                        "Turn it on in Settings → Network → Home Assistant."
                    )
                ha_url = ha_settings.get("ha_url", "")
                ha_token = ha_settings.get("ha_token", "")
            except Exception as e:
                logger.warning("Failed to read HA settings from database (%s)", type(e).__name__)
                return Delivery.own("BamDude could not read the Home Assistant settings")
        else:
            # Fallback: read directly from environment if no DB session
            import os

            ha_url = os.environ.get("HA_URL", "")
            ha_token = os.environ.get("HA_TOKEN", "")

        action_mode = str(config.get("mode") or "").strip() == "action"
        if action_mode and not (config.get("service") or "").strip():
            return False, "Action mode needs a Home Assistant service, e.g. light.turn_off or script.turn_on."

        if not ha_url or not ha_token:
            return False, (
                "Home Assistant is not configured. Please set HA URL and token in Settings → Network → Home Assistant."
            )

        # Determine which HA service to call - Default: persistent_notification.create
        service = (config.get("service") or "").strip()
        if service:
            # Allow in different forms:
            # - notify.mobile_app_<device>
            # - notify/mobile_app_<device>
            # - api/services/notify/mobile_app_<device>
            service_str = service.lstrip("/")
            if service_str.startswith("api/services/"):
                endpoint = service_str
            elif "/" in service_str:
                endpoint = f"api/services/{service_str}"
            elif "." in service_str:
                domain, svc = service_str.split(".", 1)
                endpoint = f"api/services/{domain}/{svc}"
            else:
                return False, (
                    "Invalid Home Assistant service name. Use e.g. 'notify.mobile_app_yourdevice' or 'notify/your_service'."
                )

            if not re.match(r"^api/services/[a-zA-Z0-9_]+/[a-zA-Z0-9_]+$", endpoint):
                return False, (
                    "Invalid Home Assistant service name. Domain and service must only contain letters, numbers, and underscores."
                )
        else:
            endpoint = "api/services/persistent_notification/create"

        url = f"{ha_url.rstrip('/')}/{endpoint}"
        headers = {
            "Authorization": f"Bearer {ha_token}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "title": title,
            "message": message,
        }

        # Optional custom service-data (upstream Bambuddy #1441), forwarded as
        # HA's nested "data" object — the same place an HA automation puts
        # mobile-app push options (priority, ttl, channel, group). JSON rather
        # than key=value lines so numbers stay numbers and nesting works.
        #
        # Only sent when configured: persistent_notification.create rejects
        # unknown keys, so an always-present "data" would break the default path.
        raw_data = config.get("data")
        if raw_data:
            if isinstance(raw_data, str):
                try:
                    parsed_data = json.loads(raw_data)
                except json.JSONDecodeError as e:
                    return False, f"Invalid JSON in the Data field: {e}"
            else:
                parsed_data = raw_data
            if not isinstance(parsed_data, dict):
                return False, 'The Data field must be a JSON object, e.g. {"priority": "high", "ttl": 0}'
            if variables:
                parsed_data = _fill_ha_data(parsed_data, variables)
            if parsed_data:
                payload["data"] = parsed_data

        if action_mode:
            # The configured object goes out as it is: no title, message or image, which a
            # non-notify service's schema would reject.
            payload = dict(payload.get("data") or {})
        elif image_url and service:
            # A notify.* service fetches data.image itself. Only with a custom
            # service: the default persistent_notification.create has a strict
            # schema and refuses a field it does not know. The user's own
            # "image" in the Data field wins.
            payload.setdefault("data", {}).setdefault("image", image_url)

        client = await self._get_client()
        try:
            response = await client.post(url, json=payload, headers=headers)
        except Exception as exc:
            return Delivery.from_exception(exc).redacted(
                lambda text: safe_provider_message(text, "homeassistant", config, extra_secrets=(ha_url, ha_token))
            )

        if response.status_code in (200, 201):
            return True, "Action sent to Home Assistant" if action_mode else "Notification sent via Home Assistant"
        elif response.status_code == 401:
            return False, "Home Assistant authentication failed - check your token"
        else:
            logger.debug("Home Assistant notification failed with HTTP %s", response.status_code)
            return False, f"HTTP {response.status_code} from the configured Home Assistant endpoint"

    async def _send_to_provider(
        self,
        provider: NotificationProvider,
        title: str,
        message: str,
        db: AsyncSession | None = None,
        image_data: bytes | None = None,
        event_type: str = "unknown",
        printer_id: int | None = None,
        extra_data: dict | None = None,
        variables: dict[str, Any] | None = None,
        chat_filter: Callable[[Any], bool] | None = None,
        bypass_quiet_hours: bool = False,
    ) -> tuple[bool, str]:
        """Send notification to a specific provider; the answer is a ``Delivery``.

        ``bypass_quiet_hours`` is the daily digest's: it is sent at the hour the
        operator chose for it, and a "skipped" answer here reads as a delivery.
        """
        # Check quiet hours (skip for Telegram - handled per-chat)
        if not bypass_quiet_hours and provider.provider_type != "telegram" and self._is_in_quiet_hours(provider):
            logger.info("Skipping notification to %s - quiet hours active", provider.name)
            return Delivery.skipped("Skipped - quiet hours")

        config = json.loads(provider.config) if isinstance(provider.config, str) else provider.config

        # A channel may opt out of camera frames altogether, or for some events only
        # (``photo_skip_events``, upstream #2877) -- its own settings, not event
        # toggles. NULL -- a row from before the column -- reads as on / none skipped.
        # Every photo below, uploaded or linked, comes from ``image_data``.
        if provider.attach_photo is False or event_type in (provider.photo_skip_events or ()):
            image_data = None

        try:
            if provider.provider_type == "callmebot":
                return await self._send_callmebot(config, f"{title}\n{message}")
            elif provider.provider_type == "ntfy":
                return await self._send_ntfy(config, title, message, image_data=image_data, event_type=event_type)
            elif provider.provider_type == "pushover":
                return await self._send_pushover(config, title, message, image_data=image_data)
            elif provider.provider_type == "bark":
                return await self._send_bark(
                    config, title, message, image_url=await self.photo_link(db, image_data, event_type)
                )
            elif provider.provider_type == "telegram":
                return await self._send_telegram_to_chats(
                    config,
                    f"*{title}*\n{message}",
                    db=db,
                    image_data=image_data,
                    event_type=event_type,
                    printer_id=printer_id,
                    extra_data=extra_data,
                    chat_filter=chat_filter,
                    provider_id=provider.id,
                )
            elif provider.provider_type == "email":
                # finish_photo_url is pulled from the rendered template variables
                # so _send_email can detect whether the template referenced the
                # URL and inline-embed the photo only in that case.
                finish_photo_url = (variables or {}).get("finish_photo_url")
                return await self._send_email(
                    config, title, message, image_data=image_data, finish_photo_url=finish_photo_url
                )
            elif provider.provider_type == "discord":
                return await self._send_discord(config, title, message, image_data=image_data)
            elif provider.provider_type == "webhook":
                slack = (config.get("payload_format") or "generic").strip() == "slack"
                return await self._send_webhook(
                    config,
                    title,
                    message,
                    image_data=image_data,
                    event_type=event_type,
                    variables=variables,
                    image_url=await self.photo_link(db, image_data, event_type) if slack else None,
                )
            elif provider.provider_type == "homeassistant":
                # An action sends only its Data object (upstream #2778), so building a photo for it
                # would write a snapshot nobody fetches.
                return await self._send_homeassistant(
                    config,
                    title,
                    message,
                    db=db,
                    image_url=None if _is_ha_action(provider) else await self.photo_link(db, image_data, event_type),
                    variables=variables,
                )
            elif provider.provider_type == "signal":
                return await self._send_signal(config, title, message, image_data=image_data)
            elif provider.provider_type == "notify":
                # Browser and group targets take no picture; Notify! takes only an HTTPS one.
                photo_url = (
                    await self.photo_link(db, image_data, event_type)
                    if notify_supports_photos(config.get("device_id"))
                    else None
                )
                return await self._send_notify(
                    config, title, message, image_url=photo_url, event_type=event_type, printer_id=printer_id
                )
            elif provider.provider_type == "gotify":
                return await self._send_gotify(
                    config,
                    title,
                    message,
                    event_type=event_type,
                    image_url=await self.photo_link(db, image_data, event_type),
                )
            else:
                return False, f"Unknown provider type: {provider.provider_type}"
        except Exception as e:
            # A sender answers for its service and never raises (``credential_safe_sender``), so this is
            # BamDude's own trouble on the way to it, and says nothing of the channel.
            logger.warning("Error sending notification via %s (%s)", provider.provider_type, type(e).__name__)
            return Delivery.own(safe_provider_message(str(e), provider.provider_type, config))

    async def photo_link(
        self,
        db: AsyncSession | None,
        image_data: bytes | None,
        event_type: str | None,
        *,
        absolute_only: bool = True,
    ) -> str | None:
        """A link to a short-lived copy of this frame, for whoever fetches it without a session.

        Home Assistant, Bark, Gotify and a Slack-format webhook fetch the picture
        themselves, and ``{finish_photo_url}`` is opened from a chat. The copy has
        an unguessable name and lives three days (``utils/notification_photos``);
        the link opens that one picture and nothing else -- not the archive, not
        a camera.

        Without an ``external_url`` setting there is no address another service
        could reach: None, unless the caller can use a relative path
        (``absolute_only=False``). One frame is copied once however many
        channels link it.
        """
        if not image_data or db is None:
            return None
        from backend.app.api.routes.settings import get_setting

        external_url = (await get_setting(db, "external_url") or "").strip().rstrip("/")
        if not external_url and absolute_only:
            return None

        import hashlib

        from backend.app.utils.notification_photos import (
            ROUTE_PREFIX,
            find_notification_photo,
            save_notification_photo,
        )

        digest = hashlib.sha256(image_data).hexdigest()
        filename = self._photo_copies.get(digest)
        if filename is None or find_notification_photo(filename) is None:
            try:
                filename = await asyncio.to_thread(save_notification_photo, image_data, event_type or "event")
            except Exception as exc:  # noqa: BLE001 -- a photo is never the reason a notification fails
                logger.warning("Notification photo copy was not written: %s", exc)
                return None
            if len(self._photo_copies) >= 32:
                self._photo_copies.pop(next(iter(self._photo_copies)))
            self._photo_copies[digest] = filename
        return f"{external_url}{ROUTE_PREFIX}{filename}"

    async def _build_telegram_actions(
        self,
        event_type: str,
        printer_id: int | None,
        chat_id: int,
        extra_data: dict | None = None,
    ):
        """Build inline keyboard for Telegram notifications based on event and permissions."""
        if not printer_id and event_type != "print_outcome_unchecked":
            return None

        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

        from backend.app.i18n import get_language, t

        buttons = []
        lang = await get_language()
        NS = "telegram_ui"

        try:
            from sqlalchemy import select

            from backend.app.core.database import async_session
            from backend.app.models.printer import Printer
            from backend.app.models.telegram_chat import TelegramChat

            async with async_session() as db:
                result = await db.execute(
                    select(TelegramChat).where(
                        TelegramChat.chat_id == chat_id,
                        TelegramChat.is_active == True,  # noqa: E712
                    )
                )
                tg_chat = result.scalar_one_or_none()
                if not tg_chat:
                    return None
                from backend.app.core.printer_scope import load_chat_scope  # N62 D4

                await load_chat_scope(db, tg_chat)

                # Print complete/failed → clear plate button
                if event_type in ("print_complete", "print_failed"):
                    if tg_chat.has_permission("printers:clear_plate"):
                        from backend.app.services.printer_manager import printer_manager

                        if printer_manager.is_awaiting_plate_clear(printer_id):
                            # \u26a0\ufe0f Two answers, and neither depends on something
                            # being queued behind. The pair used to be gated on
                            # ``pending > 0``, so the message announcing the LAST
                            # print in a queue carried no control at all \u2014 which
                            # is exactly when repeating is wanted. Repeat re-arms
                            # the row that just finished; see services/plate_hold \u2014
                            # and is offered only when that row exists, because
                            # the gate can be armed over nothing (2026-09-04).
                            from backend.app.services.plate_hold import waiting_archive

                            held_archive = await waiting_archive(db, printer_id)
                            gate_token = (
                                (await db.get(Printer, printer_id)).awaiting_plate_clear_token
                                if held_archive is not None
                                else None
                            )
                            answers = []
                            if held_archive is not None:
                                answers.append(
                                    InlineKeyboardButton(
                                        text=f"\U0001f501 {t(lang, NS, 'printers.btn_repeat_print')}",
                                        callback_data=(
                                            f"action:repeat_print:{printer_id}:{held_archive.id}:{gate_token}"
                                            if gate_token
                                            else f"action:repeat_print:{printer_id}:{held_archive.id}"
                                        ),
                                    )
                                )
                                answers.append(
                                    InlineKeyboardButton(
                                        text=f"\u2705 {t(lang, NS, 'printers.btn_clear_plate')}",
                                        callback_data=(
                                            f"action:clear_plate:{printer_id}:{held_archive.id}:{gate_token}"
                                            if gate_token
                                            else f"action:clear_plate:{printer_id}:{held_archive.id}"
                                        ),
                                    )
                                )
                                buttons.append(answers)

                        # «Брак…» on the completion message, gate or no gate — for
                        # the print this message ANNOUNCES and no other (spec
                        # 2026-09-11 §5). The id travels in ``extra_data`` from
                        # ``on_print_complete``; when it is absent there is no
                        # button at all. ⚠️ Never guess it from "the printer's
                        # newest completed archive": ``main.py`` sends this very
                        # notification on a path that could not identify the
                        # archive, and the guess then offered the PREVIOUS plate's
                        # parts — every tap writing defects, and a free-stock
                        # ledger correction, against the wrong print. Nothing for
                        # a failed print: there is nothing good on the plate to grade.
                        graded_archive_id = (extra_data or {}).get("archive_id")
                        if event_type == "print_complete" and graded_archive_id:
                            # A swap printer changes its own plate: its print stands as «no defects» until
                            # somebody records some (owner, 2026-12-07), so «No defects» would only repeat
                            # the default. «Defects…» stays. The reminder keeps both: a print it names is
                            # one nobody has looked at.
                            swap_printer = await db.get(Printer, printer_id) if printer_id else None
                            buttons.append(
                                self._outcome_buttons(
                                    lang,
                                    extra_data,
                                    no_defects=not (swap_printer is not None and swap_printer.swap_mode_enabled),
                                )
                            )

                # «Result not checked» reminder → the same pair, for the print it names.
                # Asked of the chat exactly as the completion message's pair is.
                if event_type == "print_outcome_unchecked" and (extra_data or {}).get("archive_id"):
                    if tg_chat.has_permission("printers:clear_plate"):
                        buttons.append(self._outcome_buttons(lang, extra_data))

                # Print progress → pause/stop buttons
                if event_type == "print_progress":
                    if tg_chat.has_permission("printers:control"):
                        buttons.append(
                            [
                                InlineKeyboardButton(
                                    text=f"\u23f8 {t(lang, NS, 'actions.btn_pause')}",
                                    callback_data=f"action:pause:{printer_id}",
                                ),
                                InlineKeyboardButton(
                                    text=f"\u23f9 {t(lang, NS, 'actions.btn_stop')}",
                                    callback_data=f"action:stop:{printer_id}",
                                ),
                            ]
                        )

                # Maintenance due → mark done buttons
                if event_type == "maintenance_due" and extra_data:
                    if tg_chat.has_permission("maintenance:update"):
                        items = extra_data.get("maintenance_items", [])
                        for item in items:
                            item_id = item.get("id")
                            if item_id:
                                buttons.append(
                                    [
                                        InlineKeyboardButton(
                                            text=f"\u2705 {item['name']}",
                                            # Trailing ":n" marks the notification
                                            # context \u2014 cb_maintenance_done then
                                            # strips the pressed button (and deletes
                                            # the whole message once none remain)
                                            # instead of redrawing the in-bot list.
                                            callback_data=f"maint:done:{item_id}:{printer_id}:n",
                                        )
                                    ]
                                )

                # A failure that opened a downtime record or joined it → Cause / Description /
                # Close (spec maintenance-downtime §6.8). The trigger ran before this notification,
                # so the open record is there to name.
                from backend.app.services.telegram_handlers import downtime_handlers

                downtime_id = await downtime_handlers.alert_record_id(db, tg_chat, event_type, printer_id)
                if downtime_id is not None:
                    buttons.append(downtime_handlers.alert_row(lang, downtime_id))
        except Exception:
            return None

        return InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None

    @staticmethod
    def _outcome_buttons(lang: str, extra_data: dict | None, *, no_defects: bool = True) -> list:
        """«Брак…» and «Без браку» for the one print a message is about (``no_defects=False``: «Брак…» alone).

        «Брак…» opens the defects prompt; «Без браку» only marks the result as
        checked (``telegram_handlers/defects``) — neither is a verdict of its own.
        The second carries the start of the print's immutable identity when the
        sender knows it: SQLite gives a deleted print's id to the next one.
        """
        from aiogram.types import InlineKeyboardButton

        from backend.app.i18n import t

        archive_id = int((extra_data or {})["archive_id"])
        identity = str((extra_data or {}).get("archive_identity") or "")[:8]
        buttons = [
            InlineKeyboardButton(
                text=f"\U0001f9ee {t(lang, 'telegram_ui', 'defects.btn_defects')}",
                callback_data=f"action:defects:{archive_id}",
            ),
        ]
        if no_defects:
            buttons.append(
                InlineKeyboardButton(
                    text=f"\u2705 {t(lang, 'telegram_ui', 'defects.btn_no_defects')}",
                    callback_data=f"defok:{archive_id}:{identity}",
                )
            )
        return buttons

    @staticmethod
    async def _with_archive_identity(event_type: str, extra_data: dict | None) -> dict | None:
        """``extra_data`` with the identity of the print a completion / reminder message is about.

        The reminder brings it; the completion message brings only the id, so it is
        read here once per send. A missing print or a failed read leaves the data
        as it was — the buttons then carry the id alone and no reaction is mapped.
        """
        if event_type not in ("print_complete", "print_outcome_unchecked"):
            return extra_data
        archive_id = (extra_data or {}).get("archive_id")
        if not archive_id or (extra_data or {}).get("archive_identity"):
            return extra_data
        try:
            from backend.app.core.database import async_session
            from backend.app.models.archive import PrintArchive

            async with async_session() as session:
                identity = await session.scalar(
                    select(PrintArchive.recovery_identity).where(PrintArchive.id == int(archive_id))
                )
        except Exception:  # noqa: BLE001 — the message goes out without it
            return extra_data
        return {**extra_data, "archive_identity": identity} if identity else extra_data

    async def _update_provider_status(
        self, db: AsyncSession, provider_id: int, delivery: Delivery, sent_config: str
    ) -> None:
        """What became of one message, on the channel's row: its last success or error, and its failure state.

        A message that was not to be sent (quiet hours, nobody subscribed) says nothing of the channel, and one
        that Telegram's chats refused says nothing of the bot (``channel_failures.record`` keeps it on the chats).
        """
        from backend.app.services import channel_failures

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if delivery.outcome == "delivered":
            values = {"last_success": now}
        elif delivery.outcome in ("failed", "token_refused", "own"):
            values = {"last_error": delivery.detail, "last_error_at": now}
        else:
            values = {}
        if values:
            await db.execute(
                update(NotificationProvider).where(NotificationProvider.id == provider_id).values(**values)
            )
        await channel_failures.record(db, provider_id, delivery, sent_config=sent_config, now=now)
        await db.commit()

    async def _get_providers_for_event(
        self,
        db: AsyncSession,
        event_field: str,
        printer_id: int | None = None,
        unscoped_only: bool = False,
    ) -> list[NotificationProvider]:
        """Get all enabled providers that want a specific event type.

        For telegram providers the per-event filter lives on TelegramChat,
        not on the provider — we always include enabled telegram providers
        here and let ``_send_telegram_to_chats()`` filter per-chat
        downstream. Other provider types (email / ntfy / pushover / discord
        / webhook / homeassistant / callmebot) keep the legacy
        provider-level event gate.

        A Home Assistant provider is not asked while the integration is switched
        off in Settings: like one switched off itself, it is sent nothing, logs
        nothing and collects no digest.

        ``unscoped_only`` is for farm-wide news that belongs to no printer —
        a sensor stands in a place, not on a machine. Without it, calling with
        ``printer_id=None`` applies no filter at all, so a provider somebody
        deliberately bound to one printer would receive everything.

        ⚠️ Both reads run under ``no_autoflush``. Callers routinely hold pending
        writes when they raise an event — a sensor loop does ``db.add(history)``
        and only commits after the alarms have gone out — and without this,
        autoflush satisfies the SELECT by writing those rows, which opens a
        write transaction on SQLite. The provider is then contacted over the
        network with that transaction still open, so a site whose internet is
        down holds the single SQLite writer for the whole connect timeout and
        unrelated background tasks fail with "database is locked". Deferring the
        flush costs nothing here: providers and templates are committed rows, so
        a pending change in the caller's session cannot be one these queries
        want.
        """
        enabled_filter = NotificationProvider.enabled.is_(True)

        # Telegram: ignore on_* — always include if enabled.
        telegram_q = select(NotificationProvider).where(
            enabled_filter,
            NotificationProvider.provider_type == "telegram",
        )
        # Non-telegram: the provider-level event gate — a JSON subscription
        # list since m157, so membership is decided in Python on the fetched
        # rows (a handful per install) rather than in SQL.
        other_q = select(NotificationProvider).where(
            enabled_filter,
            NotificationProvider.provider_type != "telegram",
        )
        with db.no_autoflush:
            rows = list((await db.execute(telegram_q)).scalars().all())
            rows.extend(p for p in (await db.execute(other_q)).scalars().all() if p.wants_event(event_field))
            if any(p.provider_type == "homeassistant" for p in rows) and not await integration_is_on(db):
                rows = [p for p in rows if p.provider_type != "homeassistant"]
        # Printer scope (m157 3b — JSON list, decided in Python like the event
        # gate): a scoped provider receives only its printers' events, and
        # ``unscoped_only`` farm-wide news reaches unscoped providers only —
        # the same semantics the single-printer binding had.
        if unscoped_only:
            rows = [p for p in rows if p.printer_ids is None]
        else:
            rows = [p for p in rows if p.allows_printer(printer_id)]
        # The in-app inbox is a channel, not a row (spec §5.1): it rides every
        # lookup so the callers' ``if not providers: return`` guards stay true.
        rows.append(notification_inbox.INBOX_CHANNEL)
        return rows

    async def _log_notification(
        self,
        db: AsyncSession,
        provider_id: int,
        event_type: str,
        title: str,
        message: str,
        success: bool,
        error_message: str | None = None,
        printer_id: int | None = None,
        printer_name: str | None = None,
    ):
        """Create a log entry for a sent notification."""
        try:
            log = NotificationLog(
                provider_id=provider_id,
                event_type=event_type,
                title=title,
                message=message,
                success=success,
                error_message=error_message,
                printer_id=printer_id,
                printer_name=printer_name,
            )
            db.add(log)
            await db.commit()
        except Exception as e:
            logger.warning("Failed to log notification: %s", e)
            # Don't fail the notification just because logging failed
            await db.rollback()

    async def _send_to_providers(
        self,
        providers: list[NotificationProvider],
        title: str,
        message: str,
        db: AsyncSession,
        event_type: str = "unknown",
        printer_id: int | None = None,
        printer_name: str | None = None,
        image_data: bytes | None = None,
        extra_data: dict | None = None,
        variables: dict[str, Any] | None = None,
        chat_filter: Callable[[Any], bool] | None = None,
        inbox_unless_subscribed_to: str | None = None,
        inbox_only_user_id: int | None = None,
    ):
        """Send notification to multiple providers and log the results.

        ``inbox_unless_subscribed_to`` narrows the in-app inbox the way
        ``chat_filter`` narrows Telegram: users subscribed to that other event
        are left out (they are told by it instead). ``inbox_only_user_id`` leaves the
        inbox of one person: whose news it is.

        All notifications are always sent immediately. If digest mode is enabled,
        the notification is ALSO queued for the daily digest summary.

        There is no "send this one immediately" switch, because everything is
        already immediate. A ``force_immediate`` flag was accepted here and
        never read, so six callers — the four AMS alarms, the plate check and
        the low-filament warning — believed they bypassed the digest and did
        not. Do not reintroduce it.
        """
        # The inbox goes out BEFORE any network provider, whatever position it
        # holds in the list. ``_get_providers_for_event`` appends the channel at
        # the END (so the callers' ``if not providers: return`` guards see a
        # non-empty list and no existing order moves), and delivering it in loop
        # order would put a dead SMTP host's whole connect timeout between the
        # event and the page — the exact delay this channel exists to avoid.
        # Never logged to notification_logs: that is the journal of external
        # deliveries and its provider_id is NOT NULL.
        for channel in providers:
            if channel.provider_type != "inbox":
                continue
            try:
                await notification_inbox.deliver(
                    db,
                    event_type=event_type,
                    title=title,
                    message=message,
                    printer_id=printer_id,
                    printer_name=printer_name,
                    extra_data=extra_data,
                    unless_subscribed_to=inbox_unless_subscribed_to,
                    only_user_id=inbox_only_user_id,
                )
            except Exception:
                logger.exception("Inbox delivery failed for %s", event_type)

        # The inbox is already delivered, above. Picked before the loop: a rollback in it expires the rows.
        for provider in [channel for channel in providers if channel.provider_type != "inbox"]:
            try:
                await _reload_if_expired(db, provider)
            except Exception as e:  # deleted meanwhile, or the database does not answer
                logger.warning(
                    "Notification of %s not sent: its channel could not be read (%s)", event_type, type(e).__name__
                )
                continue
            name, sent_config = provider.name, provider.config
            try:
                # Always send notification immediately
                delivery = Delivery.of(
                    await self._send_to_provider(
                        provider,
                        title,
                        message,
                        db,
                        image_data=image_data,
                        event_type=event_type,
                        printer_id=printer_id,
                        extra_data=extra_data,
                        variables=variables,
                        chat_filter=chat_filter,
                    )
                )
            except Exception as e:
                delivery = Delivery.own(safe_provider_message(str(e), provider.provider_type, config_dict(sent_config)))
            if delivery.success:
                logger.info("Sent notification via %s", name)
            else:
                logger.warning("Failed to send notification via %s: %s", name, delivery.detail)

            # The answer is known; what follows is BamDude's own bookkeeping, and its trouble is not the channel's.
            try:
                # Also queue for digest if enabled (digest is a summary, not a queue).
                # For telegram, skip the queue write when no active chat opted into
                # daily_digest — otherwise notification_digest_queue accumulates
                # rows that will never be delivered. Never for an HA action (upstream #2778): the
                # digest would run it again.
                if provider.daily_digest_enabled and provider.daily_digest_time and not _is_ha_action(provider):
                    should_queue = True
                    if provider.provider_type == "telegram":
                        should_queue = await self._has_telegram_digest_subscribers(provider.id)
                    if should_queue:
                        await self._queue_for_digest(
                            provider=provider,
                            event_type=event_type,
                            title=title,
                            message=message,
                            db=db,
                            printer_id=printer_id,
                            printer_name=printer_name,
                        )
                await _reload_if_expired(db, provider)
                await self._update_provider_status(db, provider.id, delivery, sent_config)
                await self._log_notification(
                    db=db,
                    provider_id=provider.id,
                    event_type=event_type,
                    title=title,
                    message=message,
                    success=delivery.success,
                    error_message=_journal_error(delivery),
                    printer_id=printer_id,
                    printer_name=printer_name,
                )
            except Exception as e:
                logger.warning("Notification via %s not written down (%s)", name, type(e).__name__)
                await db.rollback()

    async def _run_is_silent(self, db: AsyncSession, printer_id: int, archive_data: dict | None = None) -> bool:
        """A print event of a calibration print's run reaches nobody (``archive_listing.run_talks``)."""
        from backend.app.services import archive_listing

        archive_id = (archive_data or {}).get("archive_id")
        if await archive_listing.run_talks(db, printer_id, archive_id=archive_id):
            return False
        logger.info("Notification for printer %s not sent: a calibration print talks to nobody", printer_id)
        return True

    async def notify_in_app(
        self,
        db: AsyncSession,
        event_type: str,
        variables: dict[str, Any],
        printer_id: int | None = None,
        printer_name: str | None = None,
        extra_data: dict | None = None,
        only_user_id: int | None = None,
    ) -> list[int]:
        """Raise an event for the in-app inbox only (spec §3.3, ``IN_APP_ONLY_EVENTS``).

        Renders through the same templates as every other event and never looks
        at providers. Callers: the plug meter watch (``plug_meter_stalled``) and a
        virtual printer telling the sender of an upload why it was not queued
        (``vp_upload_not_queued``, to that person only: ``only_user_id``).
        """
        if printer_name and "printer" not in variables:
            variables = {**variables, "printer": printer_name}
        title, message = await self._build_message_from_template(db, event_type, variables)
        return await notification_inbox.deliver(
            db,
            event_type=event_type,
            title=title,
            message=message,
            printer_id=printer_id,
            printer_name=printer_name,
            extra_data=extra_data,
            only_user_id=only_user_id,
        )

    async def on_print_start(
        self,
        printer_id: int,
        printer_name: str,
        data: dict,
        db: AsyncSession,
        archive_data: dict | None = None,
    ):
        """Handle print start event - send notifications to relevant providers.

        Args:
            printer_id: The printer ID
            printer_name: The printer name
            data: MQTT event data with filename, subtask_name, remaining_time, raw_data
            db: Database session
            archive_data: Optional archive data with print_time_seconds from 3MF parsing
        """
        # A calibration print's run talks to nobody (``archive_listing``).
        if await self._run_is_silent(db, printer_id, archive_data):
            return
        logger.info("on_print_start called for printer %s (%s)", printer_id, printer_name)
        providers = await self._get_providers_for_event(db, "on_print_start", printer_id)
        if not providers:
            logger.info("No notification providers configured for print_start event on printer %s", printer_id)
            return

        # Use subtask_name (project name) if available, otherwise use filename
        subtask_name = data.get("subtask_name")
        if subtask_name:
            # Replace underscores with spaces for readability
            filename = subtask_name.replace("_", " ")
        else:
            filename = self._clean_filename(data.get("filename", "Unknown"))

        # Priority for estimated_time:
        # 1. Archive's print_time_seconds from 3MF parsing (most reliable)
        # 2. MQTT remaining_time (may be 0 at print start)
        # 3. raw_data mc_remaining_time
        estimated_time = None

        # Try archive data first (from 3MF parsing - most reliable)
        if archive_data and archive_data.get("print_time_seconds"):
            estimated_time = archive_data["print_time_seconds"]
            logger.debug("Using print_time_seconds from archive: %s", estimated_time)

        # Fall back to MQTT remaining_time
        if estimated_time is None:
            estimated_time = data.get("remaining_time")
            if estimated_time:
                logger.debug("Using remaining_time from MQTT: %s", estimated_time)

        # Last resort: raw_data mc_remaining_time (in minutes, convert to seconds)
        if estimated_time is None:
            raw_time = data.get("raw_data", {}).get("mc_remaining_time")
            if raw_time:
                estimated_time = raw_time * 60
                logger.debug("Using mc_remaining_time from raw_data: %s", estimated_time)

        time_str = self._format_duration(estimated_time)
        eta_str = await self._format_eta(estimated_time, db)

        variables = {
            "printer": printer_name,
            "filename": filename,
            "estimated_time": time_str,
            "eta": eta_str,
        }
        await self._add_submitter(db, variables, archive_data)

        # Extract image data for providers that support attachments (e.g. Pushover)
        image_data = None
        if archive_data:
            image_data = archive_data.get("image_data")

        logger.info("Found %s providers for print_start: %s", len(providers), [p.name for p in providers])
        title, message = await self._build_message_from_template(db, "print_start", variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "print_start",
            printer_id,
            printer_name,
            image_data=image_data,
            variables=variables,
        )

    async def on_print_complete(
        self,
        printer_id: int,
        printer_name: str,
        status: str,
        data: dict,
        db: AsyncSession,
        archive_data: dict | None = None,
    ):
        """Handle print complete event - send notifications to relevant providers."""
        # A calibration print's run talks to nobody (``archive_listing``).
        if await self._run_is_silent(db, printer_id, archive_data):
            return
        logger.info("on_print_complete called for printer %s (%s), status=%s", printer_id, printer_name, status)

        # Determine event type based on status
        if status == "completed":
            event_field = "on_print_complete"
            event_type = "print_complete"
        elif status in ("failed",):
            event_field = "on_print_failed"
            event_type = "print_failed"
        elif status in ("aborted", "stopped", "cancelled"):
            event_field = "on_print_stopped"
            event_type = "print_stopped"
        else:
            logger.warning("Unknown print status '%s', defaulting to on_print_complete", status)
            event_field = "on_print_complete"
            event_type = "print_complete"

        providers = await self._get_providers_for_event(db, event_field, printer_id)
        if not providers:
            logger.info("No notification providers configured for %s event on printer %s", event_field, printer_id)
            return

        # Use subtask_name (project name) if available, otherwise use filename
        subtask_name = data.get("subtask_name")
        if subtask_name:
            filename = subtask_name.replace("_", " ")
        else:
            filename = self._clean_filename(data.get("filename", "Unknown"))

        variables = {
            "printer": printer_name,
            "filename": filename,
            "duration": "Unknown",
            "filament_grams": "Unknown",
            "reason": "Unknown",
        }
        # Also with no archive (a print whose start was missed): empty then, never a placeholder.
        await self._add_submitter(db, variables, archive_data)

        if archive_data:
            # {{duration}} on completion / failure / stopped events is the
            # *actual* elapsed time (#1198) — slicer's pre-print
            # ``print_time_seconds`` estimate is only used as a last-resort
            # fallback when the timestamps couldn't be derived (e.g. a row
            # missing ``started_at`` from a partially-recovered archive).
            # Without this preference, a print cancelled 2 minutes into a
            # 3-hour estimate notified "duration: 3h" — the slicer estimate.
            duration_seconds = archive_data.get("actual_time_seconds") or archive_data.get("print_time_seconds")
            if duration_seconds:
                variables["duration"] = self._format_duration(duration_seconds)
            if archive_data.get("actual_filament_grams"):
                variables["filament_grams"] = f"{archive_data['actual_filament_grams']:.1f}"
            if status == "failed" and archive_data.get("failure_reason"):
                # Stored as a key (upstream #2974); a notification is read by a person.
                from backend.app.utils.failure_reasons import reason_label

                variables["reason"] = reason_label(archive_data["failure_reason"])
            if archive_data.get("finish_photo_url"):
                variables["finish_photo_url"] = archive_data["finish_photo_url"]

            # Build per-slot breakdown string with AMS info when available
            if archive_data.get("usage_results"):
                parts = []
                for u in archive_data["usage_results"]:
                    ams_id = u.get("ams_id", 0)
                    tray_id = u.get("tray_id", 0)
                    material = u.get("material", "Unknown") or "Unknown"
                    used = u.get("weight_used", 0)
                    slot_label = tray_ids.usage_slot_label(ams_id, tray_id)
                    parts.append(f"{slot_label} {material}: {used:.1f}g")
                variables["filament_details"] = " | ".join(parts)
            elif archive_data.get("filament_slots"):
                parts = []
                for slot in archive_data["filament_slots"]:
                    raw_grams = slot.get("used_g_raw")
                    if raw_grams is not None and raw_grams <= 0:
                        # A support filament the slice weighs at 0.00 g (upstream #3939): listed
                        # for the mapping, nothing to report by weight.
                        continue
                    ftype = slot.get("type", "Unknown") or "Unknown"
                    used = slot.get("used_g", 0)
                    parts.append(f"{ftype}: {used:.1f}g")
                variables["filament_details"] = " | ".join(parts)

            # Add progress for partial prints
            if archive_data.get("progress") is not None:
                variables["progress"] = str(archive_data["progress"])

        # Extract image data for providers that support attachments (e.g. Pushover)
        image_data = None
        if archive_data:
            image_data = archive_data.get("image_data")

        logger.info("Found %s providers for %s: %s", len(providers), event_field, [p.name for p in providers])
        title, message = await self._build_message_from_template(db, event_type, variables)
        # The archive this message is about, for the keyboard builder. Absent on
        # the no-archive path (``main.py``: "Could not find archive for print
        # complete"), and the button is then not offered at all — see
        # ``_build_telegram_actions``.
        archive_id = (archive_data or {}).get("archive_id")
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            event_type,
            printer_id,
            printer_name,
            image_data=image_data,
            extra_data={"archive_id": archive_id} if archive_id else None,
            variables=variables,
        )

    async def on_print_pause(
        self,
        printer_id: int,
        printer_name: str,
        filename: str | None,
        reason_code: str,
        reason_label: str,
        db: AsyncSession,
        hms_code: str | None = None,
        image_data: bytes | None = None,
    ):
        """Handle RUNNING→PAUSE edge — fanout to providers that opted in.

        ``reason_code`` is the normalised key from
        ``hms_errors.classify_pause_reason`` (user / filament_runout /
        door_open / presence_check / file_pause_command / plate_objects /
        ai_spaghetti / ai_first_layer_defect / foreign_object / hms_other /
        unknown). ``reason_label`` is the operator-facing description that
        substitutes into the ``{reason}`` template variable; precise HMS
        descriptions win over generic labels when available.
        ``hms_code`` is the matched HMS code for downstream forensics; not
        rendered in the default template but available as ``{hms_code}``
        for operators who want to override the body.
        """
        # A calibration print's run talks to nobody (``archive_listing``).
        if await self._run_is_silent(db, printer_id):
            return
        logger.info(
            "on_print_pause called for printer %s (%s) reason=%s hms=%s",
            printer_id,
            printer_name,
            reason_code,
            hms_code,
        )
        providers = await self._get_providers_for_event(db, "on_print_paused", printer_id)
        if not providers:
            logger.info("No notification providers configured for print_paused on printer %s", printer_id)
            return

        clean_filename = self._clean_filename(filename) if filename else "Unknown"

        variables = {
            "printer": printer_name,
            "filename": clean_filename,
            "reason": reason_label or "Unknown",
            "reason_code": reason_code,
            "hms_code": hms_code or "",
        }

        title, message = await self._build_message_from_template(db, "print_paused", variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "print_paused",
            printer_id,
            printer_name,
            image_data=image_data,
            variables=variables,
        )

    async def on_print_resume(
        self,
        printer_id: int,
        printer_name: str,
        filename: str | None,
        paused_for_seconds: int | None,
        db: AsyncSession,
        image_data: bytes | None = None,
    ):
        """Handle PAUSE→RUNNING edge — fanout to providers that opted in.

        ``paused_for_seconds`` is the elapsed time since the matching pause
        edge (tracked in ``main._pause_started_at``); falls back to
        ``"Unknown"`` in the body when the resume hits without a recorded
        start (e.g. BamDude restarted while the printer was paused).
        """
        # A calibration print's run talks to nobody (``archive_listing``).
        if await self._run_is_silent(db, printer_id):
            return
        logger.info(
            "on_print_resume called for printer %s (%s) paused_for=%s",
            printer_id,
            printer_name,
            paused_for_seconds,
        )
        providers = await self._get_providers_for_event(db, "on_print_resumed", printer_id)
        if not providers:
            logger.info("No notification providers configured for print_resumed on printer %s", printer_id)
            return

        clean_filename = self._clean_filename(filename) if filename else "Unknown"
        paused_for_str = self._format_duration(paused_for_seconds) if paused_for_seconds else "Unknown"

        variables = {
            "printer": printer_name,
            "filename": clean_filename,
            "paused_for": paused_for_str,
        }

        title, message = await self._build_message_from_template(db, "print_resumed", variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "print_resumed",
            printer_id,
            printer_name,
            image_data=image_data,
            variables=variables,
        )

    async def on_print_progress(
        self,
        printer_id: int,
        printer_name: str,
        filename: str,
        progress: int,
        db: AsyncSession,
        remaining_time: int | None = None,
        image_data: bytes | None = None,
        estimated_minutes: float | None = None,
        image_supplier: Callable[[], Awaitable[bytes | None]] | None = None,
    ):
        """Handle print progress milestone (25%, 50%, 75%).

        The duration floor (#28) is applied HERE, per recipient, not before
        the fan-out: every telegram chat carries its own floor and every other
        provider its own (m157) — an admin's 60-minute floor must not
        decide for an operator's chat that wants 10, and a phone push and an
        email digest legitimately want different floors. There is NO global
        value: unset (or 0) simply means "always send". ``image_supplier``
        keeps the ~15 s camera grab lazy — it runs only once somebody is
        actually going to receive the message.
        """
        # A calibration print's run talks to nobody (``archive_listing``).
        if await self._run_is_silent(db, printer_id):
            return
        providers = await self._get_providers_for_event(db, "on_print_progress", printer_id)
        if not providers:
            return

        def _own_floor(row) -> int:
            floor = getattr(row, "progress_min_duration_minutes", None)
            # Anything that isn't an honest integer — NULL, or a test double —
            # means "no floor was set", never "guess one".
            return floor if isinstance(floor, int) else 0

        def _chat_passes(chat) -> bool:
            return self._passes_progress_floor(_own_floor(chat), estimated_minutes)

        kept = []
        any_recipients = False
        has_telegram = False
        for p in providers:
            if p.provider_type == "telegram":
                kept.append(p)
                has_telegram = True
            elif p.provider_type == "inbox":
                # The inbox has no duration floor of its own, and counting it
                # here unconditionally would defeat everyone else's: the "muted
                # by duration floors" exit would never fire again and
                # image_supplier() — a live camera fetch — would be paid on
                # every milestone. Whether anybody actually wants it is asked
                # below, and only once nothing else has cleared.
                kept.append(p)
            elif self._passes_progress_floor(_own_floor(p), estimated_minutes):
                kept.append(p)
                any_recipients = True

        if has_telegram and not any_recipients:
            # Decide whether ANY subscribed chat clears its floor before
            # paying for the snapshot; _send_telegram_to_chats re-applies the
            # same filter per chat at send time.
            from sqlalchemy import select as _select

            from backend.app.core.printer_scope import load_chat_scope  # N62 D4
            from backend.app.models.telegram_chat import TelegramChat

            active_chats = list(
                (await db.execute(_select(TelegramChat).where(TelegramChat.is_active.is_(True)))).scalars()
            )
            for chat in active_chats:
                await load_chat_scope(db, chat)
            any_recipients = any(c.should_notify("print_progress") and _chat_passes(c) for c in active_chats)

        if not any_recipients and any(p.provider_type == "inbox" for p in kept):
            # The same question the telegram block above asks, for the in-app
            # channel: somebody who deliberately subscribed to print_progress
            # should still get the milestone when every provider's floor mutes
            # it — otherwise that checkbox is inert on exactly the provider-less
            # farm this inbox exists for. Asked only once nothing else has
            # cleared, so a farm where nobody subscribed still skips the grab.
            any_recipients = await notification_inbox.has_subscriber(db, "print_progress")

        if not any_recipients:
            logger.info(
                "Progress milestone %s%% on %s muted by duration floors (estimated %s min)",
                progress,
                printer_name,
                f"{estimated_minutes:.0f}" if estimated_minutes is not None else "unknown",
            )
            return

        if image_data is None and image_supplier is not None:
            image_data = await image_supplier()

        providers = kept
        eta_str = await self._format_eta(remaining_time, db)

        variables = {
            "printer": printer_name,
            "filename": self._clean_filename(filename),
            "progress": str(progress),
            "remaining_time": self._format_duration(remaining_time) if remaining_time else "Unknown",
            "eta": eta_str,
        }

        title, message = await self._build_message_from_template(db, "print_progress", variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "print_progress",
            printer_id,
            printer_name,
            image_data=image_data,
            variables=variables,
            chat_filter=_chat_passes,
        )

    async def on_print_missing_spool_assignment(
        self,
        printer_id: int,
        printer_name: str,
        missing_slots: list[dict[str, str]],
        db: AsyncSession,
    ):
        """Handle print-start event when required trays are missing spool assignments."""
        # A calibration print's run talks to nobody (``archive_listing``).
        if await self._run_is_silent(db, printer_id):
            return
        if not missing_slots:
            return

        providers = await self._get_providers_for_event(db, "on_print_missing_spool_assignment", printer_id)
        if not providers:
            return

        missing_slot_names = ", ".join(slot.get("slot", "Unknown") for slot in missing_slots)
        detail_lines = []
        for slot in missing_slots:
            slot_name = slot.get("slot", "Unknown")
            profile = slot.get("profile", "Unknown")
            detail_lines.append(f"- {slot_name}: {profile}")
        missing_profile_details = "\n".join(detail_lines)

        variables = {
            "printer": printer_name,
            "missing_slots": missing_slot_names,
            "missing_slot_details": missing_profile_details,
        }

        title, message = await self._build_message_from_template(db, "print_missing_spool_assignment", variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "print_missing_spool_assignment",
            printer_id,
            printer_name,
            variables=variables,
        )

    async def on_print_usage_not_recorded(
        self,
        printer_id: int,
        printer_name: str,
        missing_slots: list[dict[str, str]],
        db: AsyncSession,
    ):
        """A finished print left filament uncharged: its trays had no spool to charge (audit D4).

        The missing-spool-assignment EVENT — same provider toggle, Telegram
        subscription and inbox entry — with its own template, because that
        event's template says the print STARTED without an assignment.
        """
        # A calibration print's run talks to nobody (``archive_listing``).
        if await self._run_is_silent(db, printer_id):
            return
        if not missing_slots:
            return

        providers = await self._get_providers_for_event(db, "on_print_missing_spool_assignment", printer_id)
        if not providers:
            return

        variables = {
            "printer": printer_name,
            "missing_slots": ", ".join(slot.get("slot", "Unknown") for slot in missing_slots),
            "missing_slot_details": "\n".join(
                f"- {slot.get('slot', 'Unknown')}: {slot.get('grams', '?')} g {slot.get('profile', 'Unknown')}"
                for slot in missing_slots
            ),
        }

        title, message = await self._build_message_from_template(db, "print_usage_not_recorded", variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "print_missing_spool_assignment",
            printer_id,
            printer_name,
            variables=variables,
        )

    async def on_print_usage_spool_changed(
        self,
        printer_id: int,
        printer_name: str,
        changed_slots: list[dict[str, str]],
        db: AsyncSession,
    ):
        """A finished print's slot named a Spoolman spool that is another one now (m266).

        Not charged, and the slot's binding removed (spec ``spoolman-binding-identity`` §8).
        The missing-spool-assignment EVENT — same toggle, subscription and inbox entry —
        with its own template. ``changed_slots`` carry ``slot``, ``grams`` (empty when no
        figure could be worked out for the bound spool) and ``spool`` (the Spoolman number).
        """
        # A calibration print's run talks to nobody (``archive_listing``).
        if await self._run_is_silent(db, printer_id):
            return
        if not changed_slots:
            return

        providers = await self._get_providers_for_event(db, "on_print_missing_spool_assignment", printer_id)
        if not providers:
            return

        def _line(slot: dict[str, str]) -> str:
            grams = f"{slot['grams']} g, " if slot.get("grams") else ""
            return f"- {slot.get('slot', 'Unknown')}: {grams}Spoolman #{slot.get('spool', '?')}"

        variables = {
            "printer": printer_name,
            "missing_slots": ", ".join(slot.get("slot", "Unknown") for slot in changed_slots),
            "missing_slot_details": "\n".join(_line(slot) for slot in changed_slots),
        }

        title, message = await self._build_message_from_template(db, "print_usage_spool_changed", variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "print_missing_spool_assignment",
            printer_id,
            printer_name,
            variables=variables,
        )

    async def on_printer_offline(self, printer_id: int, printer_name: str, db: AsyncSession):
        """Handle printer offline event."""
        providers = await self._get_providers_for_event(db, "on_printer_offline", printer_id)
        if not providers:
            return

        variables = {"printer": printer_name}

        title, message = await self._build_message_from_template(db, "printer_offline", variables)
        await self._send_to_providers(
            providers, title, message, db, "printer_offline", printer_id, printer_name, variables=variables
        )

    async def on_printer_error(
        self,
        printer_id: int | None,
        printer_name: str,
        error_type: str,
        db: AsyncSession,
        error_detail: str | None = None,
        image_data: bytes | None = None,
    ):
        """Handle printer error event (AMS issues, etc.)."""
        providers = await self._get_providers_for_event(db, "on_printer_error", printer_id)
        if not providers:
            return

        variables = {
            "printer": printer_name,
            "error_type": error_type,
            "error_detail": error_detail or "No details available",
        }

        title, message = await self._build_message_from_template(db, "printer_error", variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "printer_error",
            printer_id,
            printer_name,
            image_data=image_data,
            variables=variables,
        )

    async def on_ai_failure_detection(
        self,
        printer_id: int,
        printer_name: str,
        task_name: str,
        confidence: float | None,
        action: str,
        db: AsyncSession,
        image_data: bytes | None = None,
        print_quality: int | None = None,
    ):
        """Handle AI failure-detection event from the farm's detector (Obico or OctoEverywhere).

        Obico sends its failure score as confidence; OctoEverywhere has none and sends
        print_quality (1-10) instead, which also names it as the detector (upstream Bambuddy).

        Split out of on_printer_error (#1794) so a user can subscribe to AI
        alerts without also being paged for every HMS hardware code.
        """
        # A calibration print's run talks to nobody (``archive_listing``).
        if await self._run_is_silent(db, printer_id):
            return
        providers = await self._get_providers_for_event(db, "on_ai_failure_detection", printer_id)
        if not providers:
            return

        variables = {
            "printer": printer_name,
            "task_name": task_name or "current job",
            "confidence": f"{confidence:.2f}" if confidence is not None else "N/A",
            "action": action,
            "provider": "OctoEverywhere" if print_quality is not None else "Obico",
            "print_quality": f"{print_quality}/10" if print_quality is not None else "N/A",
        }

        title, message = await self._build_message_from_template(db, "ai_failure_detection", variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "ai_failure_detection",
            printer_id,
            printer_name,
            image_data=image_data,
            variables=variables,
        )

    async def on_plate_changer_empty(
        self,
        printer_id: int,
        printer_name: str,
        capacity: int,
        db: AsyncSession,
        count_unknown: bool = False,
    ):
        """A swap printer's plate changer used its last plate (upstream #3575): from now on the queue sends it
        nothing until a person refills the changer and resets the count.

        ``count_unknown`` is the other way a printer gets here: its count could not be saved, so it is treated
        as empty. The event's body, the default or an edited one, describes a used-up changer and would send
        somebody to refill a full one, so that case takes its own body in the system language; the title still
        comes from the template.
        """
        providers = await self._get_providers_for_event(db, "on_plate_changer_empty", printer_id)
        if not providers:
            return
        variables = {"printer": printer_name, "capacity": str(capacity)}
        title, message = await self._build_message_from_template(db, "plate_changer_empty", variables)
        if count_unknown:
            from backend.app.i18n import current_language, t

            message = t(current_language(), "notify_ui", "plate_changer_count_unknown", printer=printer_name)
        await self._send_to_providers(
            providers, title, message, db, "plate_changer_empty", printer_id, printer_name, variables=variables
        )

    async def on_plate_not_empty(
        self,
        printer_id: int,
        printer_name: str,
        db: AsyncSession,
        difference_percent: float | None = None,
        image_data: bytes | None = None,
    ):
        """Handle plate not empty event - objects detected on build plate before print.

        ``image_data`` is the frame the check judged, so the operator sees what
        was found on the plate without walking to the printer.
        """
        providers = await self._get_providers_for_event(db, "on_plate_not_empty", printer_id)
        if not providers:
            return

        variables = {
            "printer": printer_name,
            "difference_percent": f"{difference_percent:.1f}" if difference_percent else "N/A",
        }

        title, message = await self._build_message_from_template(db, "plate_not_empty", variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "plate_not_empty",
            printer_id,
            printer_name,
            image_data=image_data,
            variables=variables,
        )

    async def on_filament_deficit(
        self,
        printer_id: int,
        printer_name: str,
        print_name: str,
        shortfalls: list,
        db,
    ):
        """A print has started that will exhaust at least one mapped slot.

        ⚠️ **Sent after the print is already going.** This is deliberate — the
        decision was to warn, not to gate: a farm routinely finishes a spool
        mid-plate on purpose, and refusing to dispatch would stop work the
        operator intended. The message says so, so nobody reads it as "we
        stopped it for you".

        Only the worst slot is named. A message listing four slots with four
        gram figures is not read; the operator needs to know a swap is coming
        and which spool goes first.
        """
        providers = await self._get_providers_for_event(db, "on_filament_deficit", printer_id)
        if not providers or not shortfalls:
            return

        worst = max(shortfalls, key=lambda s: s.missing_grams)
        variables = {
            "printer": printer_name,
            "print_name": print_name or "",
            "slot": worst.slot_label,
            "needed": f"{worst.needed_grams:g}",
            "available": f"{worst.available_grams:g}",
            "missing": f"{worst.missing_grams:g}",
        }

        title, message = await self._build_message_from_template(db, "filament_deficit", variables)
        await self._send_to_providers(
            providers, title, message, db, "filament_deficit", printer_id, printer_name, variables=variables
        )

    async def on_filament_low(
        self,
        printer_id: int,
        printer_name: str,
        slot: int | str,
        remaining_percent: int,
        db: AsyncSession,
        color: str | None = None,
    ):
        """Handle low filament event.

        ``slot`` accepts the canonical label ("A1", "Ext-L", "HT-A") as well as a
        bare number — the template renders it verbatim, and a label is what every
        other slot-shaped message in BamDude carries.
        """
        providers = await self._get_providers_for_event(db, "on_filament_low", printer_id)
        if not providers:
            return

        variables = {
            "printer": printer_name,
            "slot": str(slot),
            "remaining_percent": str(remaining_percent),
            "color": color or "",
        }

        title, message = await self._build_message_from_template(db, "filament_low", variables)
        await self._send_to_providers(
            providers, title, message, db, "filament_low", printer_id, printer_name, variables=variables
        )

    async def on_filament_runout(
        self,
        printer_id: int,
        printer_name: str,
        slot: int | str,
        kind: str,
        db: AsyncSession,
        spool_name: str | None = None,
    ):
        """A spool ran out mid-print.

        Two shapes: ``kind="autoswitch"`` renders the informational
        switched-to-backup template; anything else (``pause`` / ``external``)
        renders the waiting-for-filament one, which doubles as the
        human-in-the-loop prompt — assigning the replacement spool is what
        routes the rest of the print's grams to the right reel. The caller
        never fires this for ``ambiguous`` events.
        """
        providers = await self._get_providers_for_event(db, "on_filament_runout", printer_id)
        if not providers:
            return

        variables = {
            "printer": printer_name,
            "slot": str(slot),
            "spool": spool_name or "",
        }
        template_key = "filament_runout_backup" if kind == "autoswitch" else "filament_runout"
        title, message = await self._build_message_from_template(db, template_key, variables)
        # ``template_key`` picks the message; the chat-facing event_type is
        # ALWAYS "filament_runout" — "filament_runout_backup" is not in the
        # chat vocabulary, and sending it as the event type made telegram
        # chats silently unreachable for runouts (should_notify never
        # matched). One per-chat toggle covers both flavours.
        await self._send_to_providers(
            providers, title, message, db, "filament_runout", printer_id, printer_name, variables=variables
        )

    async def on_maintenance_due(
        self,
        printer_id: int,
        printer_name: str,
        maintenance_items: list[dict],
        db: AsyncSession,
    ):
        """Handle maintenance due event - sends notification when maintenance is due or warning."""
        if not maintenance_items:
            return

        providers = await self._get_providers_for_event(db, "on_maintenance_due", printer_id)
        if not providers:
            logger.info("No notification providers configured for maintenance_due event on printer %s", printer_id)
            return

        # Format maintenance items list
        items_list = []
        for item in maintenance_items:
            status = "OVERDUE" if item.get("is_due") else "Soon"
            items_list.append(f"- {item['name']} ({status})")
        items_str = "\n".join(items_list)

        variables = {
            "printer": printer_name,
            "items": items_str,
        }

        logger.info("Found %s providers for maintenance_due: %s", len(providers), [p.name for p in providers])
        title, message = await self._build_message_from_template(db, "maintenance_due", variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "maintenance_due",
            printer_id,
            printer_name,
            extra_data={"maintenance_items": maintenance_items},
            variables=variables,
        )

    async def on_ams_humidity_high(
        self,
        printer_id: int,
        printer_name: str,
        ams_label: str,
        humidity: float,
        threshold: float,
        db: AsyncSession,
    ):
        """Handle AMS high humidity alarm event. Sent immediately, like everything else."""
        providers = await self._get_providers_for_event(db, "on_ams_humidity_high", printer_id)
        if not providers:
            return

        variables = {
            "printer": printer_name,
            "ams_label": ams_label,
            "humidity": f"{humidity:.0f}",
            "threshold": f"{threshold:.0f}",
        }

        title, message = await self._build_message_from_template(db, "ams_humidity_high", variables)
        # Immediate, like every notification here. This once asked to bypass
        # the digest through a flag that was never read.
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "ams_humidity_high",
            printer_id,
            printer_name,
            variables=variables,
        )

    async def on_ams_drying_suspended(
        self,
        printer_id: int,
        printer_name: str,
        ams_label: str,
        humidity: float,
        threshold: float,
        cycles: int,
        db: AsyncSession,
        *,
        never_heated: bool = False,
    ):
        """Auto-drying has given up on one AMS unit.

        ⚠️ This one reports that BamDude has STOPPED acting, which is why it is
        on by default and fires at most once per suspension. Silence here reads
        as "still drying" — and the humidity alarm the operator is already
        getting says the opposite of what actually happened.

        ``never_heated`` sends the message for a unit whose printer accepted the
        drying commands but never heated (upstream #3478). Same provider switch
        and same delivery event: either way BamDude has stopped drying that unit.
        """
        providers = await self._get_providers_for_event(db, "on_ams_drying_suspended", printer_id)
        if not providers:
            return

        variables = {
            "printer": printer_name,
            "ams_label": ams_label,
            "humidity": f"{humidity:.0f}",
            "threshold": f"{threshold:.0f}",
            "cycles": str(cycles),
        }

        template = "ams_drying_not_heating" if never_heated else "ams_drying_suspended"
        title, message = await self._build_message_from_template(db, template, variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "ams_drying_suspended",
            printer_id,
            printer_name,
            variables=variables,
        )

    async def on_ams_drying_complete(self, printer_id: int, printer_name: str, cycle, db: AsyncSession):
        """An AMS drying cycle ran to term (upstream #3714), whoever started it.

        ``cycle`` is the MQTT client's ``DryingCycleEnd``. Only a cycle that
        ended on its own with its countdown all but run out is announced
        (``spool_drying.ran_to_term``): one cut off by a power loss or stopped
        by BamDude is not, however little was left on its clock. The duration
        and temperature are the spool record's; unknown reads ``?``. A
        scheduled drying sends this as well as ``scheduled_drying_completed``.
        """
        from backend.app.services.spool_drying import drying_record, ran_to_term
        from backend.app.utils.tray_ids import unit_name

        if not ran_to_term(cycle):
            return
        providers = await self._get_providers_for_event(db, "on_ams_drying_complete", printer_id)
        if not providers:
            return
        record = drying_record(cycle)
        variables = {
            "printer": printer_name,
            "ams_label": unit_name(cycle.ams_id),
            "duration": str(record.hours) if record is not None and record.hours is not None else "?",
            "temperature": str(record.temp) if record is not None and record.temp is not None else "?",
        }
        title, message = await self._build_message_from_template(db, "ams_drying_complete", variables)
        await self._send_to_providers(
            providers, title, message, db, "ams_drying_complete", printer_id, printer_name, variables=variables
        )

    async def _send_scheduled_drying(self, event: str, printer_id: int, printer_name: str, variables: dict, db):
        providers = await self._get_providers_for_event(db, f"on_{event}", printer_id)
        if not providers:
            return
        title, message = await self._build_message_from_template(db, event, variables)
        await self._send_to_providers(
            providers, title, message, db, event, printer_id, printer_name, variables=variables
        )

    async def on_scheduled_drying_started(
        self, printer_id, printer_name, ams_label, filament, temp, hours, schedule, db: AsyncSession
    ):
        """A scheduled AMS drying has started (spec 60-specs/scheduled-drying-spec)."""
        variables = {
            "printer": printer_name,
            "ams_label": ams_label,
            "filament": str(filament),
            "temp": str(temp),
            "hours": str(hours),
            "schedule": schedule,
        }
        await self._send_scheduled_drying("scheduled_drying_started", printer_id, printer_name, variables, db)

    async def on_scheduled_drying_completed(
        self, printer_id, printer_name, ams_label, temp, hours, schedule, db: AsyncSession
    ):
        """A scheduled AMS drying ran its course."""
        variables = {
            "printer": printer_name,
            "ams_label": ams_label,
            "temp": str(temp),
            "hours": str(hours),
            "schedule": schedule,
        }
        await self._send_scheduled_drying("scheduled_drying_completed", printer_id, printer_name, variables, db)

    async def on_scheduled_drying_failed(self, printer_id, printer_name, ams_label, reason, schedule, db: AsyncSession):
        """A scheduled AMS drying did not happen — window passed, unsupported, over the unit's limit.

        On by default: the operator asked for it, and silence would read as "it dried".
        """
        variables = {"printer": printer_name, "ams_label": ams_label, "reason": reason, "schedule": schedule}
        await self._send_scheduled_drying("scheduled_drying_failed", printer_id, printer_name, variables, db)

    async def on_ams_temperature_high(
        self,
        printer_id: int,
        printer_name: str,
        ams_label: str,
        temperature: float,
        threshold: float,
        db: AsyncSession,
    ):
        """Handle AMS high temperature alarm event. Sent immediately, like everything else."""
        providers = await self._get_providers_for_event(db, "on_ams_temperature_high", printer_id)
        if not providers:
            return

        variables = {
            "printer": printer_name,
            "ams_label": ams_label,
            "temperature": f"{temperature:.1f}",
            "threshold": f"{threshold:.1f}",
        }

        title, message = await self._build_message_from_template(db, "ams_temperature_high", variables)
        # Immediate, like every notification here. This once asked to bypass
        # the digest through a flag that was never read.
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "ams_temperature_high",
            printer_id,
            printer_name,
            variables=variables,
        )

    async def on_ams_ht_humidity_high(
        self,
        printer_id: int,
        printer_name: str,
        ams_label: str,
        humidity: float,
        threshold: float,
        db: AsyncSession,
    ):
        """Handle AMS-HT high humidity alarm event. Sent immediately, like everything else."""
        providers = await self._get_providers_for_event(db, "on_ams_ht_humidity_high", printer_id)
        if not providers:
            return

        variables = {
            "printer": printer_name,
            "ams_label": ams_label,
            "humidity": f"{humidity:.0f}",
            "threshold": f"{threshold:.0f}",
        }

        # Use the same template as regular AMS (can create separate templates later if needed)
        title, message = await self._build_message_from_template(db, "ams_humidity_high", variables)
        # Immediate, like every notification here. This once asked to bypass
        # the digest through a flag that was never read.
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "ams_ht_humidity_high",
            printer_id,
            printer_name,
            variables=variables,
        )

    async def on_ams_ht_temperature_high(
        self,
        printer_id: int,
        printer_name: str,
        ams_label: str,
        temperature: float,
        threshold: float,
        db: AsyncSession,
    ):
        """Handle AMS-HT high temperature alarm event. Sent immediately, like everything else."""
        providers = await self._get_providers_for_event(db, "on_ams_ht_temperature_high", printer_id)
        if not providers:
            return

        variables = {
            "printer": printer_name,
            "ams_label": ams_label,
            "temperature": f"{temperature:.1f}",
            "threshold": f"{threshold:.1f}",
        }

        # Use the same template as regular AMS (can create separate templates later if needed)
        title, message = await self._build_message_from_template(db, "ams_temperature_high", variables)
        # Immediate, like every notification here. This once asked to bypass
        # the digest through a flag that was never read.
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "ams_ht_temperature_high",
            printer_id,
            printer_name,
            variables=variables,
        )

    # Which provider column governs which message. Two columns against five
    # templates on purpose: the raise and its all-clear are never divided —
    # switching off the all-clear while keeping the alarm is the AMS fault this
    # avoids — while "tell me about the room" versus "tell me about the device"
    # is a division people do make. The map itself lives in
    # ``notification_events`` since 2026-09-18, because ``GET /notifications/events``
    # needs the same answer and a second copy is exactly the drift that endpoint
    # exists to end.
    _SENSOR_ALERT_FIELDS = SENSOR_ALERT_FIELDS

    async def on_sensor_alert(self, event, db: AsyncSession):
        """One sensor alert, raised or cleared.

        A target binding may belong to a printer. Room and storage alerts stay
        unscoped so a printer-only recipient cannot see another target.
        """
        from backend.app.i18n import get_language, t

        field = self._SENSOR_ALERT_FIELDS.get(event.template)
        if field is None:
            return
        printer_id = getattr(event, "printer_id", None)
        providers = await self._get_providers_for_event(
            db, field, printer_id=printer_id, unscoped_only=printer_id is None
        )
        if not providers:
            return

        variables = dict(event.variables)
        quantity = variables.get("quantity")
        if quantity:
            # The template row was seeded once in the system language; the key
            # substituted raw would be an English word inside that sentence.
            variables["quantity"] = t(await get_language(), "measurements", quantity)

        title, message = await self._build_message_from_template(db, event.template, variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            event.template,
            printer_id=printer_id,
            variables=variables,
            chat_filter=_unscoped_chat if printer_id is None else None,
        )

    async def on_ha_sensor_alert(
        self, printer_id: int, printer_name: str, sensor_name: str, state: str, db: AsyncSession
    ):
        providers = await self._get_providers_for_event(db, "on_ha_sensor_alert", printer_id=printer_id)
        if not providers:
            return
        variables = {"printer": printer_name, "sensor": sensor_name, "state": state}
        title, message = await self._build_message_from_template(db, "ha_sensor_alert", variables)
        await self._send_to_providers(
            providers, title, message, db, "ha_sensor_alert", printer_id=printer_id, variables=variables
        )

    async def on_location_ha_sensor_alert(self, location_name: str, sensor_name: str, state: str, db: AsyncSession):
        providers = await self._get_providers_for_event(db, "on_location_ha_sensor_alert", unscoped_only=True)
        if not providers:
            return
        variables = {"location": location_name, "sensor": sensor_name, "state": state}
        title, message = await self._build_message_from_template(db, "location_ha_sensor_alert", variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "location_ha_sensor_alert",
            variables=variables,
            chat_filter=_unscoped_chat,
        )

    async def on_bed_cooled(
        self,
        printer_id: int,
        printer_name: str,
        bed_temp: float,
        threshold: float,
        filename: str,
        db: AsyncSession,
    ):
        """Handle bed cooled event - bed temperature dropped below threshold after print."""
        # A calibration print's run talks to nobody (``archive_listing``).
        if await self._run_is_silent(db, printer_id):
            return
        providers = await self._get_providers_for_event(db, "on_bed_cooled", printer_id)
        if not providers:
            return

        variables = {
            "printer": printer_name,
            "bed_temp": f"{bed_temp:.0f}",
            "threshold": f"{threshold:.0f}",
            "filename": self._clean_filename(filename) if filename else "Unknown",
        }

        title, message = await self._build_message_from_template(db, "bed_cooled", variables)
        await self._send_to_providers(
            providers, title, message, db, "bed_cooled", printer_id, printer_name, variables=variables
        )

    async def on_first_layer_complete(
        self,
        printer_id: int,
        printer_name: str,
        filename: str,
        total_layers: int,
        db: AsyncSession,
        image_data: bytes | None = None,
    ):
        """Handle first layer complete event."""
        # A calibration print's run talks to nobody (``archive_listing``).
        if await self._run_is_silent(db, printer_id):
            return
        providers = await self._get_providers_for_event(db, "on_first_layer_complete", printer_id)
        if not providers:
            return

        variables = {
            "printer": printer_name,
            "filename": self._clean_filename(filename),
            "total_layers": str(total_layers),
        }

        title, message = await self._build_message_from_template(db, "first_layer_complete", variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "first_layer_complete",
            printer_id,
            printer_name,
            image_data=image_data,
            variables=variables,
        )

    async def on_pause_coming_up(
        self,
        printer_id: int,
        printer_name: str,
        filename: str,
        layer: int,
        total_layers: int,
        minutes: int | None,
        db: AsyncSession,
    ):
        """A pause the slicer put into the running print is coming up (``services/pause_warning``).

        ``minutes`` is the estimate, or ``None`` when only the layer is known -- the
        heads-up is then sent on the layer before the pause.
        """
        # A calibration print's run talks to nobody (``archive_listing``).
        if await self._run_is_silent(db, printer_id):
            return
        providers = await self._get_providers_for_event(db, "on_pause_coming_up", printer_id)
        if not providers:
            return

        from backend.app.i18n import get_language, t

        language = await get_language()
        variables = {
            "printer": printer_name,
            "filename": self._clean_filename(filename),
            "layer": str(layer),
            "total_layers": str(total_layers),
            "minutes": "" if minutes is None else str(minutes),
            "time_to_pause": (
                t(language, "pause_warning", "next_layer")
                if minutes is None
                else t(language, "pause_warning", "in_minutes", minutes=minutes)
            ),
        }

        title, message = await self._build_message_from_template(db, "pause_coming_up", variables)
        await self._send_to_providers(
            providers, title, message, db, "pause_coming_up", printer_id, printer_name, variables=variables
        )

    async def on_print_outcome_unchecked(self, reminder, db: AsyncSession):
        """A completed print's result has not been checked (``archive_outcome.remind_due``).

        Sent once per print, after the sweep has stamped and committed it. The link
        opens the list of unchecked prints; opening it records nothing. In Telegram
        the message carries «Брак…» and «Без браку» for that print.
        """
        providers = await self._get_providers_for_event(db, "on_print_outcome_unchecked", reminder.printer_id)
        if not providers:
            return

        from backend.app.api.routes.settings import get_setting
        from backend.app.core.timezones import server_timezone
        from backend.app.models.printer import Printer

        printer_name = ""
        if reminder.printer_id is not None:
            printer_name = await db.scalar(select(Printer.name).where(Printer.id == reminder.printer_id)) or ""
        finished_at = ""
        if reminder.completed_at is not None:
            finished = reminder.completed_at
            if finished.tzinfo is None:
                finished = finished.replace(tzinfo=timezone.utc)
            finished_at = finished.astimezone(server_timezone()).strftime("%Y-%m-%d %H:%M")
        external_url = (await get_setting(db, "external_url") or "").strip().rstrip("/")
        variables = {
            "printer": printer_name or "-",
            "filename": self._clean_filename(reminder.print_name or "Unknown"),
            "finished_at": finished_at,
            "archive_url": f"{external_url}/archives?outcome=unchecked" if external_url else "",
        }

        title, message = await self._build_message_from_template(db, "print_outcome_unchecked", variables)
        await self._send_to_providers(
            providers,
            title,
            message.rstrip(),
            db,
            "print_outcome_unchecked",
            reminder.printer_id,
            printer_name or None,
            extra_data={"archive_id": reminder.archive_id, "archive_identity": reminder.identity},
            variables=variables,
        )

    def clear_template_cache(self):
        """Clear the template cache. Call this when templates are updated."""
        self._template_cache.clear()

    async def send_user_print_email(
        self,
        event_type: str,
        created_by_id: int | None,
        printer_name: str,
        filename: str,
        db: AsyncSession,
        image_data: bytes | None = None,
        finish_photo_url: str | None = None,
    ) -> None:
        """Send a print event email notification to the user who submitted the job.

        Args:
            event_type: 'user_print_start', 'user_print_complete', 'user_print_failed', or 'user_print_stopped'
            created_by_id: User ID who submitted the print job (from archive)
            printer_name: Name of the printer
            filename: Raw filename or subtask name
            db: Database session
        """
        if created_by_id is None:
            logger.debug("[EMAIL] Skipping user print email (%s): no created_by_id", event_type)
            return

        try:
            # Check if advanced auth is enabled - required for user email notifications
            from backend.app.models.settings import Settings

            result = await db.execute(select(Settings).where(Settings.key == "advanced_auth_enabled"))
            setting = result.scalar_one_or_none()
            if not setting or setting.value.lower() != "true":
                logger.debug("[EMAIL] Skipping user print email (%s): advanced_auth not enabled", event_type)
                return

            # Check if user notifications are enabled (admin-controlled toggle)
            notif_enabled_result = await db.execute(
                select(Settings).where(Settings.key == "user_notifications_enabled")
            )
            notif_enabled_setting = notif_enabled_result.scalar_one_or_none()
            if notif_enabled_setting and notif_enabled_setting.value.lower() == "false":
                logger.debug("[EMAIL] Skipping user print email (%s): user_notifications_enabled is false", event_type)
                return

            # Check SMTP settings are configured - required for sending emails
            from backend.app.services.email_service import get_smtp_settings, send_user_print_notification

            smtp_settings = await get_smtp_settings(db)
            if not smtp_settings:
                logger.debug("[EMAIL] Skipping user print email (%s): SMTP settings not configured", event_type)
                return

            # Load user preferences
            from backend.app.models.user import User
            from backend.app.models.user_email_pref import UserEmailPreference

            user_result = await db.execute(select(User).where(User.id == created_by_id))
            user = user_result.scalar_one_or_none()
            if user is None or not user.email:
                logger.debug(
                    "[EMAIL] Skipping user print email (%s): user %s not found or has no email address",
                    event_type,
                    created_by_id,
                )
                return

            # Load user's notification preferences
            pref_result = await db.execute(
                select(UserEmailPreference).where(UserEmailPreference.user_id == created_by_id)
            )
            pref = pref_result.scalar_one_or_none()

            # Determine if this event type should be sent
            should_send = False
            if event_type == "user_print_start":
                should_send = pref is None or pref.notify_print_start
            elif event_type == "user_print_complete":
                should_send = pref is None or pref.notify_print_complete
            elif event_type == "user_print_failed":
                should_send = pref is None or pref.notify_print_failed
            elif event_type == "user_print_stopped":
                should_send = pref is None or pref.notify_print_stopped

            if not should_send:
                logger.debug(
                    "[EMAIL] Skipping user print email (%s): user %s has notifications disabled for this event",
                    event_type,
                    created_by_id,
                )
                return

            logger.info(
                "[EMAIL] Sending user print email: event=%s, user=%s (%s), printer=%s, file=%s",
                event_type,
                user.username,
                user.email,
                printer_name,
                filename,
            )

            # Build variables
            variables = {
                "printer": printer_name,
                "filename": self._clean_filename(filename),
                "finish_photo_url": finish_photo_url or "",
            }

            # Send the email
            await send_user_print_notification(
                db=db,
                event_type=event_type,
                user_email=user.email,
                username=user.username,
                variables=variables,
                image_data=image_data,
            )
            logger.info("[EMAIL] User print email sent: event=%s → %s", event_type, user.email)
        except Exception as e:
            logger.warning("Failed to send user print email notification: %s", e, exc_info=True)

    # ==================== Queue Notifications ====================

    async def on_queue_job_added(
        self,
        job_name: str,
        target: str,
        db: AsyncSession,
        printer_id: int | None = None,
        printer_name: str | None = None,
    ):
        """Handle queue job added event."""
        providers = await self._get_providers_for_event(db, "on_queue_job_added", printer_id)
        if not providers:
            return

        variables = {
            "job_name": job_name,
            "target": target,  # e.g., "Printer1" or "Any X1C"
            "printer": printer_name or target,
        }

        title, message = await self._build_message_from_template(db, "queue_job_added", variables)
        await self._send_to_providers(
            providers, title, message, db, "queue_job_added", printer_id, printer_name, variables=variables
        )

    async def on_queue_job_started(
        self,
        job_name: str,
        printer_id: int,
        printer_name: str,
        db: AsyncSession,
        estimated_time: int | None = None,
    ):
        """Handle queue job started printing event."""
        # A calibration print's run talks to nobody (``archive_listing``).
        if await self._run_is_silent(db, printer_id):
            return
        providers = await self._get_providers_for_event(db, "on_queue_job_started", printer_id)
        if not providers:
            return

        eta_str = await self._format_eta(estimated_time, db)

        variables = {
            "job_name": job_name,
            "printer": printer_name,
            "estimated_time": self._format_duration(estimated_time),
            "eta": eta_str,
        }

        title, message = await self._build_message_from_template(db, "queue_job_started", variables)
        await self._send_to_providers(
            providers, title, message, db, "queue_job_started", printer_id, printer_name, variables=variables
        )

    async def on_queue_job_waiting(
        self,
        job_name: str,
        target_model: str,
        waiting_reason: str,
        db: AsyncSession,
        printer_id: int | None = None,
        printer_name: str | None = None,
    ):
        """Handle a queued job that waits for something only a person can do.

        Without a printer it is AutoQueue's committed digest of actionable
        obstacles: the whole farm's («Any X1C: …»), naming no printer, so a
        provider or a chat somebody bound to one printer does not get it
        (upstream e05a91744). Unscoped recipients and the inbox do.

        With one it is a printer queue's job waiting for filament under
        «Loaded filament first» (G02 N12): that printer's news, for whoever
        follows it, as a skipped job is.
        """
        if printer_id is None:
            providers = await self._get_providers_for_event(db, "on_queue_job_waiting", unscoped_only=True)
        else:
            providers = await self._get_providers_for_event(db, "on_queue_job_waiting", printer_id)
        if not providers:
            return

        variables = {
            "job_name": job_name,
            "target_model": target_model,
            "waiting_reason": waiting_reason,
        }

        title, message = await self._build_message_from_template(db, "queue_job_waiting", variables)
        if printer_id is not None:
            await self._send_to_providers(
                providers, title, message, db, "queue_job_waiting", printer_id, printer_name, variables=variables
            )
            return
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "queue_job_waiting",
            variables=variables,
            chat_filter=_unscoped_chat,
        )

    async def on_filament_out_of_stock(
        self,
        job_name: str,
        target_model: str,
        filament: str,
        db: AsyncSession,
        printer_id: int | None = None,
        printer_name: str | None = None,
    ):
        """A queued job waits for a filament the inventory has none of (upstream #3590, G02 N16).

        Sent by the queues only while ``filament_override_inventory`` is on, once for each channel a job newly
        waits for with none left. A model's job (AutoQueue) names no printer: unscoped recipients and the
        inbox get it, as ``queue_job_waiting`` without one. A printer queue's job is that printer's news.
        """
        if printer_id is None:
            providers = await self._get_providers_for_event(db, "on_filament_out_of_stock", unscoped_only=True)
        else:
            providers = await self._get_providers_for_event(db, "on_filament_out_of_stock", printer_id)
        if not providers:
            return
        variables = {"job_name": job_name, "target_model": target_model, "filament": filament}
        title, message = await self._build_message_from_template(db, "filament_out_of_stock", variables)
        if printer_id is not None:
            await self._send_to_providers(
                providers, title, message, db, "filament_out_of_stock", printer_id, printer_name, variables=variables
            )
            return
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "filament_out_of_stock",
            variables=variables,
            chat_filter=_unscoped_chat,
        )

    async def on_queue_job_skipped(
        self,
        job_name: str,
        printer_id: int,
        printer_name: str,
        reason: str,
        db: AsyncSession,
    ):
        """Handle job skipped event (e.g., previous print failed)."""
        providers = await self._get_providers_for_event(db, "on_queue_job_skipped", printer_id)
        if not providers:
            return

        variables = {
            "job_name": job_name,
            "printer": printer_name,
            "reason": reason,
        }

        title, message = await self._build_message_from_template(db, "queue_job_skipped", variables)
        await self._send_to_providers(
            providers, title, message, db, "queue_job_skipped", printer_id, printer_name, variables=variables
        )

    async def on_queue_job_failed(
        self,
        job_name: str,
        printer_id: int | None,
        printer_name: str | None,
        reason: str,
        db: AsyncSession,
    ):
        """Handle job failed to start event (upload error, etc.)."""
        providers = await self._get_providers_for_event(db, "on_queue_job_failed", printer_id)
        if not providers:
            return
        from backend.app.i18n import current_language
        from backend.app.i18n.api_errors import translate_sentence

        variables = {
            "job_name": job_name,
            "printer": printer_name or "Unknown",
            "reason": translate_sentence(reason, current_language()),
        }

        title, message = await self._build_message_from_template(db, "queue_job_failed", variables)
        await self._send_to_providers(
            providers, title, message, db, "queue_job_failed", printer_id, printer_name, variables=variables
        )

    async def on_queue_completed(
        self,
        completed_count: int,
        db: AsyncSession,
    ):
        """Handle all queue jobs completed event."""
        providers = await self._get_providers_for_event(db, "on_queue_completed", None)
        if not providers:
            return

        variables = {
            "completed_count": str(completed_count),
        }

        title, message = await self._build_message_from_template(db, "queue_completed", variables)
        await self._send_to_providers(providers, title, message, db, "queue_completed", variables=variables)

    async def on_printer_queue_completed(
        self,
        printer_id: int,
        printer_name: str,
        db: AsyncSession,
    ):
        """Handle a single printer's queue draining (no pending items left).

        Distinct from ``on_queue_completed``, which is global ("every printer
        idle"). This fires per-printer the moment one printer finishes its own
        queue, so a paused / manual-start item on another printer can't
        suppress it.
        """
        providers = await self._get_providers_for_event(db, "on_printer_queue_completed", printer_id)
        if not providers:
            return

        variables = {"printer": printer_name}

        title, message = await self._build_message_from_template(db, "printer_queue_completed", variables)
        await self._send_to_providers(
            providers, title, message, db, "printer_queue_completed", printer_id, printer_name, variables=variables
        )

    # ==================== Inventory Stock Alerts ====================
    #
    # Fired by ``stock_forecast_alerts.StockForecastAlerts`` (a background tick
    # over ``forecast_engine``), never by a page. Adapted from upstream
    # Bambuddy ``37c9d5f2`` (#1184), ``318430f0f`` (#3196).

    @staticmethod
    def _stock_filament_name(material: str, subtype: str | None, color: str | None) -> str:
        """``{filament}`` — which SKU the alert is about: material, subtype and
        colour. The forecast groups by colour, so the material alone names two
        SKUs alike. A colour that only repeats the subtype is named once — in
        Spoolman mode the subtype stands in for a colour name that is not stored."""
        sub_text = (subtype or "").strip()
        color_text = (color or "").strip()
        if color_text.casefold() == sub_text.casefold():
            color_text = ""
        return " ".join(part for part in (material.strip(), sub_text, color_text) if part)

    async def on_stock_reorder_alert(
        self,
        material: str,
        brand: str | None,
        stock_g: float,
        rate_g_day: float,
        days_left: int,
        db: AsyncSession,
        subtype: str | None = None,
        color: str | None = None,
    ):
        """Fire when an inventory SKU reaches its reorder point."""
        await self._send_stock_reorder(
            material, brand, stock_g, rate_g_day, days_left, db, subtype=subtype, color=color
        )

    async def _send_stock_reorder(
        self,
        material: str,
        brand: str | None,
        stock_g: float,
        rate_g_day: float,
        days_left: int,
        db: AsyncSession,
        *,
        subtype: str | None,
        color: str | None,
        skip_break_subscribers: bool = False,
        template: str = "stock_reorder_alert",
        extra: dict[str, str] | None = None,
    ):
        """The reorder message. ``skip_break_subscribers`` is the copy sent for a
        SKU that is already in stock BREAK: it reaches only recipients who asked
        for "reorder" and not for "break" — everyone else has just been told the
        worse news — so each recipient gets one message. All three recipient
        kinds are narrowed: providers by their subscription, Telegram by the
        chat's, the inbox by the user's.
        """
        providers = await self._get_providers_for_event(db, "on_stock_reorder_alert", None)
        chat_filter = None
        if skip_break_subscribers:
            providers = [
                p
                for p in providers
                if p.provider_type in ("telegram", "inbox") or not p.wants_event("on_stock_break_alert")
            ]

            def chat_filter(chat) -> bool:
                from backend.app.models.telegram_chat import DEFAULT_NOTIFY_EVENTS

                events = chat.notify_events if chat.notify_events is not None else DEFAULT_NOTIFY_EVENTS
                return "stock_break_alert" not in events

        if not providers:
            return

        variables = {
            "material": material,
            "subtype": subtype or "",
            "color": color or "",
            "filament": self._stock_filament_name(material, subtype, color),
            "brand": brand or "",
            "stock_g": f"{stock_g:.0f}",
            "rate_g_day": f"{rate_g_day:.1f}",
            "days_left": str(days_left),
            **(extra or {}),
        }

        title, message = await self._build_message_from_template(db, template, variables)
        await self._send_to_providers(
            providers,
            title,
            message,
            db,
            "stock_reorder_alert",
            variables=variables,
            chat_filter=chat_filter,
            inbox_unless_subscribed_to="stock_break_alert" if skip_break_subscribers else None,
        )

    async def on_spare_parts_low(
        self,
        item: str,
        remaining: float,
        min_quantity: float,
        unit: str,
        db: AsyncSession,
    ):
        """Fire when a spare part falls below its minimum (once per fall — the stock's writer decides)."""
        providers = await self._get_providers_for_event(db, "on_spare_parts_low", None)
        if not providers:
            return
        variables = {
            "item": item,
            "remaining": f"{remaining:g}",
            "min": f"{min_quantity:g}",
            "unit": unit,
        }
        title, message = await self._build_message_from_template(db, "spare_parts_low", variables)
        await self._send_to_providers(providers, title, message, db, "spare_parts_low", variables=variables)

    async def on_stock_break_alert(
        self,
        material: str,
        brand: str | None,
        stock_g: float,
        rate_g_day: float,
        days_left: int,
        lead_time_days: int,
        db: AsyncSession,
        subtype: str | None = None,
        color: str | None = None,
    ):
        """Fire when a stock break is detected (stock runs out before lead time).

        A break is "reorder, urgently", and break and reorder are exclusive per
        SKU — so a recipient subscribed to "reorder" alone would hear nothing
        about a SKU first seen in break. They get the reorder text afterwards
        (G05 Р31, upstream 318430f0f); nobody gets both.
        """
        try:
            await self._send_stock_break(
                material, brand, stock_g, rate_g_day, days_left, lead_time_days, db, subtype=subtype, color=color
            )
        finally:
            try:
                await self._send_stock_reorder(
                    material,
                    brand,
                    stock_g,
                    rate_g_day,
                    days_left,
                    db,
                    subtype=subtype,
                    color=color,
                    skip_break_subscribers=True,
                )
            except Exception:
                logger.exception("Stock reorder copy of a break failed for %s", material)

    async def on_external_app_message(
        self,
        db: AsyncSession,
        *,
        sender,
        title: str,
        message: str,
        level: str,
        link: str | None = None,
    ) -> dict[str, int]:
        """Another program's message (spec external-app-messages-spec): the inbox for everybody subscribed,
        and every provider and Telegram chat that turned ``external_app_message`` on.

        The SENDER is added here, never by the editable template, so no edit can make an app's message pass
        for BamDude's own: the inbox keeps it in ``extra_data["sender"]`` (the page shows «From: …»), the
        other channels get a last line ``— <key> · <owner>``. The inbox row carries the sender's level; the
        other channels see it as ``{level_icon}`` in the title. Farm-wide: no printer, so a printer-scoped
        provider receives it like the other farm-wide news. Returns how many people and channels it reached.
        """
        from backend.app.services import external_messages

        event = external_messages.EVENT
        variables = {
            "title": title,
            "message": message,
            "level": level,
            "level_icon": external_messages.LEVEL_ICONS[level],
            "link": link or "",
            "sender": sender.label,
        }
        rendered_title, rendered_message = await self._build_message_from_template(db, event, variables)
        rendered_message = rendered_message.rstrip()
        extra = {"sender": sender.as_extra(), **({"link": link} if link else {})}
        providers = await self._get_providers_for_event(db, "on_external_app_message", None)
        external = [p for p in providers if p.provider_type != "inbox"]

        inbox_ids: list[int] = []
        try:
            inbox_ids = await notification_inbox.deliver(
                db,
                event_type=event,
                title=rendered_title,
                message=rendered_message,
                extra_data=extra,
                severity=level,
            )
        except Exception:
            logger.exception("Inbox delivery of an external app message from key %s failed", sender.api_key_id)
        if external:
            await self._send_to_providers(
                external,
                rendered_title,
                f"{rendered_message}\n\n– {sender.label}",
                db,
                event,
                variables=variables,
            )
        logger.info(
            "External app message from key %s (%s): %d inbox recipient(s), %d channel(s)",
            sender.api_key_id,
            level,
            len(inbox_ids),
            len(external),
        )
        return {"inbox_recipients": len(inbox_ids), "channels": len(external)}

    async def on_drukarmy_take(
        self,
        db: AsyncSession,
        *,
        user_id: int,
        project_id: int | None,
        request: str,
        order: str,
        headline: str,
        what: str,
    ) -> None:
        """What became of a take from PrintArmy (``drukarmy_news`` has the words): the inbox of who took it
        (``user_id``), and every provider and Telegram chat that turned ``drukarmy_take`` on. With no order any
        more it leads to the orders, where such takes are."""
        from backend.app.api.routes.settings import get_setting

        page = f"/projects/{project_id}" if project_id is not None else "/projects"  # the app has no /orders
        external_url = (await get_setting(db, "external_url") or "").strip().rstrip("/")
        variables = {
            "request": request,
            "order": order,
            "headline": headline,
            "what": what,
            "url": f"{external_url}{page}" if external_url else "",
        }
        providers = await self._get_providers_for_event(db, "on_drukarmy_take", None)
        title, message = await self._build_message_from_template(db, "drukarmy_take", variables)
        await self._send_to_providers(
            providers,
            title,
            message.rstrip(),
            db,
            "drukarmy_take",
            extra_data={"url": page},
            variables=variables,
            inbox_only_user_id=user_id,
        )

    async def on_stock_depleted(
        self,
        material: str,
        brand: str | None,
        stock_g: float,
        rate_g_day: float,
        days_left: int,
        lead_time_days: int,
        db: AsyncSession,
        subtype: str | None = None,
        color: str | None = None,
    ):
        """A SKU whose every spool is archived and that no other brand covers ran out.

        Not a new event: it reaches exactly whom a stock break reaches (the
        break subscribers, and the reorder-only ones as the break's copy) under
        the same event types, so no provider, chat or inbox subscription
        changes. Only the text is its own (``stock_depleted_alert``): "will run
        out before replenishment, 0 g left" was untrue of a colour already gone.
        """
        try:
            await self._send_stock_break(
                material,
                brand,
                stock_g,
                rate_g_day,
                days_left,
                lead_time_days,
                db,
                subtype=subtype,
                color=color,
                template="stock_depleted_alert",
            )
        finally:
            try:
                await self._send_stock_reorder(
                    material,
                    brand,
                    stock_g,
                    rate_g_day,
                    days_left,
                    db,
                    subtype=subtype,
                    color=color,
                    skip_break_subscribers=True,
                    template="stock_depleted_alert",
                    extra={"lead_time_days": str(lead_time_days)},
                )
            except Exception:
                logger.exception("Stock reorder copy of a ran-out colour failed for %s", material)

    async def _send_stock_break(
        self,
        material: str,
        brand: str | None,
        stock_g: float,
        rate_g_day: float,
        days_left: int,
        lead_time_days: int,
        db: AsyncSession,
        *,
        subtype: str | None,
        color: str | None,
        template: str = "stock_break_alert",
    ):
        providers = await self._get_providers_for_event(db, "on_stock_break_alert", None)
        if not providers:
            return

        variables = {
            "material": material,
            "subtype": subtype or "",
            "color": color or "",
            "filament": self._stock_filament_name(material, subtype, color),
            "brand": brand or "",
            "stock_g": f"{stock_g:.0f}",
            "rate_g_day": f"{rate_g_day:.1f}",
            "days_left": str(days_left),
            "lead_time_days": str(lead_time_days),
        }

        title, message = await self._build_message_from_template(db, template, variables)
        await self._send_to_providers(providers, title, message, db, "stock_break_alert", variables=variables)

    async def _queue_for_digest(
        self,
        provider: NotificationProvider,
        event_type: str,
        title: str,
        message: str,
        db: AsyncSession,
        printer_id: int | None = None,
        printer_name: str | None = None,
    ):
        """Queue a notification for later delivery in the daily digest."""
        try:
            queue_entry = NotificationDigestQueue(
                provider_id=provider.id,
                event_type=event_type,
                title=title,
                message=message,
                printer_id=printer_id,
                printer_name=printer_name,
            )
            db.add(queue_entry)
            await db.commit()
            logger.info("Queued notification for digest: %s for provider %s", event_type, provider.name)
        except Exception as e:
            logger.warning("Failed to queue notification for digest: %s", e)
            await db.rollback()

    async def send_digest(self, provider_id: int):
        """Send all queued notifications as a single digest for a provider."""
        from backend.app.core.database import async_session

        async with async_session() as db:
            # Get the provider
            result = await db.execute(select(NotificationProvider).where(NotificationProvider.id == provider_id))
            provider = result.scalar_one_or_none()

            if not provider or not provider.enabled:
                return
            if provider.provider_type == "homeassistant" and not await integration_is_on(db):
                return

            if _is_ha_action(provider):
                # An action has no digest (upstream #2778): sending one would run the service again,
                # with nothing to fill its placeholders. Drop what was queued before the provider
                # became an action.
                await db.execute(
                    delete(NotificationDigestQueue).where(NotificationDigestQueue.provider_id == provider_id)
                )
                await db.commit()
                return

            # Get all queued notifications for this provider
            result = await db.execute(
                select(NotificationDigestQueue)
                .where(NotificationDigestQueue.provider_id == provider_id)
                .order_by(NotificationDigestQueue.created_at)
            )
            queue_entries = list(result.scalars().all())

            # Events a failed digest kept past their retry window are dropped,
            # unsent. ``created_at`` is naive UTC, as the model's default writes it.
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            stale = [
                e for e in queue_entries if e.created_at and now - e.created_at > timedelta(hours=DIGEST_RETRY_HOURS)
            ]
            if stale:
                for entry in stale:
                    await db.delete(entry)
                await db.commit()
                logger.info(
                    "Dropped %s digest event(s) older than %s h for %s", len(stale), DIGEST_RETRY_HOURS, provider.name
                )
                queue_entries = [e for e in queue_entries if e not in stale]

            # A production day can have work to report even when no notification was queued.
            if not queue_entries and provider.provider_type != "telegram":
                logger.debug("No queued notifications for provider %s", provider.name)
                return

            if queue_entries:
                [(title, body)] = digest_messages(queue_entries, now)
            else:
                from backend.app.models.telegram_chat import TelegramChat

                if not await db.scalar(
                    select(TelegramChat.id)
                    .where(
                        TelegramChat.provider_id == provider.id,
                        TelegramChat.is_active.is_(True),
                        TelegramChat.daily_digest.is_(True),
                        TelegramChat.digest_format == "production",
                    )
                    .limit(1)
                ):
                    return
                title, body = "BamDude", ""
            provider_name, sent_config = provider.name, provider.config
            await db.commit()  # several messages take a while: no transaction stays open meanwhile

            # Send the digest. Telegram has its own dedicated path that fans
            # out only to chats with daily_digest=True (see method docstring
            # for context — the legacy path used should_notify("unknown")
            # which rejected every chat). Each chat gets the events of the
            # printers it reaches (N62 acceptance A04).
            if provider.provider_type == "telegram":
                config = json.loads(provider.config) if isinstance(provider.config, str) else provider.config
                delivery = Delivery.of(
                    await self._send_telegram_digest_to_chats(
                        config, title, body, provider_id=provider.id, entries=queue_entries, now=now
                    )
                )
            else:
                delivery = await self._send_in_turn(
                    digest_messages(queue_entries, now, limit=MESSAGE_LIMIT.get(provider.provider_type)),
                    lambda part: self._send_to_provider(provider, *part, db, bypass_quiet_hours=True),
                )
            if delivery.success:
                logger.info("Sent daily digest with %s events to %s", len(queue_entries), provider_name)
            else:
                logger.warning("Failed to send daily digest to %s: %s", provider_name, delivery.detail)

            # The queue goes only with a delivered digest: a failed one keeps its
            # events for the next attempt (dropped after DIGEST_RETRY_HOURS). Before
            # the rest, which must not bring a delivered digest back tomorrow.
            if delivery.success:
                for entry in queue_entries:
                    await db.delete(entry)
                await db.commit()

            try:
                await self._update_provider_status(db, provider_id, delivery, sent_config)
            except Exception as e:
                logger.warning("Digest of %s not written on its channel (%s)", provider_name, type(e).__name__)
                await db.rollback()

            # Log the digest
            await self._log_notification(
                db=db,
                provider_id=provider_id,
                event_type="daily_digest",
                title=title,
                message=body,
                success=delivery.success,
                error_message=_journal_error(delivery),
            )

    def _minutes_to_look_at(self) -> list[str]:
        """This minute, once, and those the last look ran past: a long digest must not cost the next channel its own."""
        minute = datetime.now().replace(second=0, microsecond=0)
        last, self._last_digest_check = self._last_digest_check, minute
        passed = 1 if last is None else round((minute - last).total_seconds() / 60)
        if not 0 <= passed <= _DIGEST_CATCH_UP:
            passed = 1
        return [(minute - timedelta(minutes=ago)).strftime("%H:%M") for ago in reversed(range(passed))]

    async def check_and_send_digests(self):
        """Check all providers and send digests if it's their scheduled time."""
        from backend.app.core.database import async_session

        minutes = self._minutes_to_look_at()
        if not minutes:
            return

        async with async_session() as db:
            # Find all providers with digest enabled at this time
            result = await db.execute(
                select(NotificationProvider).where(
                    NotificationProvider.enabled.is_(True),
                    NotificationProvider.daily_digest_enabled.is_(True),
                    NotificationProvider.daily_digest_time.in_(minutes),
                )
            )
            providers = result.scalars().all()

            for provider in providers:
                try:
                    await self.send_digest(provider.id)
                except Exception as e:
                    logger.error("Error sending digest for provider %s: %s", provider.id, e)

    def start_digest_scheduler(self):
        """Start the background scheduler for daily digest notifications."""
        if self._digest_scheduler_task is None:
            self._digest_scheduler_task = asyncio.create_task(self._digest_scheduler_loop())
            logger.info("Notification digest scheduler started")

    def stop_digest_scheduler(self):
        """Stop the background scheduler for daily digests."""
        if self._digest_scheduler_task:
            self._digest_scheduler_task.cancel()
            self._digest_scheduler_task = None
            logger.info("Notification digest scheduler stopped")

    async def _digest_scheduler_loop(self):
        """Background loop that checks for scheduled digests every minute."""
        while True:
            try:
                await self.check_and_send_digests()
            except Exception as e:
                logger.error("Error in digest scheduler: %s", e)
            # The «result not checked» reminder rides this loop: one indexed
            # query a minute, and nothing else when no print is due.
            try:
                from backend.app.services import archive_outcome

                await archive_outcome.remind_due()
            except Exception as e:
                logger.error("Error in the unchecked-print reminder sweep: %s", e)
            # So does the look at the channels themselves: which stopped delivering, and which work again.
            try:
                from backend.app.services import channel_failures

                await channel_failures.review()
            except Exception as e:
                logger.error("Error in the review of the notification channels: %s", e)

            # Wait until the next minute
            await asyncio.sleep(60)


# Global instance
notification_service = NotificationService()
