"""Support endpoints for debug logging and support bundle generation."""

import asyncio
import gc
import importlib.metadata
import ipaddress
import json
import logging
import os
import platform
import re
import tempfile
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import BinaryIO

import psutil
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Receive, Scope, Send

from backend.app.core.auth import RequestCredentials, RequirePermission, request_credentials
from backend.app.core.config import APP_VERSION, settings
from backend.app.core.database import async_session
from backend.app.core.permissions import Permission
from backend.app.core.process_resources import collect_fd_info
from backend.app.core.sensitive_settings import is_sensitive_setting
from backend.app.core.websocket import ws_manager
from backend.app.models.archive import PrintArchive
from backend.app.models.notification import NotificationProvider
from backend.app.models.printer import Printer
from backend.app.models.project import Project
from backend.app.models.settings import Settings
from backend.app.models.smart_plug import SmartPlug
from backend.app.models.spool import Spool
from backend.app.models.user import User
from backend.app.services.discovery import detect_container_runtime, is_running_in_docker
from backend.app.services.log_reader import (
    LogReadDeadlineExceeded,
    LogReadUnavailable,
    collect_diagnostic_sensitive_strings,
    file_work,
    read_log_entries,
    read_sanitized_log_tail,
    sanitize_log_content,
    write_sanitized_log_snapshot,
)
from backend.app.services.network_utils import get_network_interfaces
from backend.app.services.printer_manager import printer_manager
from backend.app.utils.http import build_content_disposition
from backend.app.utils.printer_models import PRINTER_MODEL_ID_MAP, PRINTER_MODEL_MAP

router = APIRouter(prefix="/support", tags=["support"])
logger = logging.getLogger(__name__)

_BUNDLE_MODEL_NAMES = frozenset((*PRINTER_MODEL_MAP, *PRINTER_MODEL_MAP.values(), *PRINTER_MODEL_ID_MAP))


class DebugLoggingState(BaseModel):
    enabled: bool
    enabled_at: str | None = None
    duration_seconds: int | None = None


class DebugLoggingToggle(BaseModel):
    enabled: bool


async def _get_debug_setting(db: AsyncSession) -> tuple[bool, datetime | None]:
    """Get debug logging state from database."""
    result = await db.execute(select(Settings).where(Settings.key == "debug_logging_enabled"))
    enabled_setting = result.scalar_one_or_none()

    result = await db.execute(select(Settings).where(Settings.key == "debug_logging_enabled_at"))
    enabled_at_setting = result.scalar_one_or_none()

    enabled = enabled_setting.value.lower() == "true" if enabled_setting else False
    enabled_at = None
    if enabled_at_setting and enabled_at_setting.value:
        try:
            enabled_at = datetime.fromisoformat(enabled_at_setting.value)
            if enabled_at.tzinfo is None:
                enabled_at = enabled_at.replace(tzinfo=timezone.utc)
        except ValueError:
            pass  # Ignore malformed timestamp; enabled_at stays None

    return enabled, enabled_at


async def _set_debug_setting(db: AsyncSession, enabled: bool) -> datetime | None:
    """Set debug logging state in database."""
    # Update or create enabled setting
    result = await db.execute(select(Settings).where(Settings.key == "debug_logging_enabled"))
    setting = result.scalar_one_or_none()
    if setting:
        setting.value = str(enabled).lower()
    else:
        db.add(Settings(key="debug_logging_enabled", value=str(enabled).lower()))

    # Update enabled_at timestamp
    enabled_at = datetime.now(tz=timezone.utc) if enabled else None
    result = await db.execute(select(Settings).where(Settings.key == "debug_logging_enabled_at"))
    at_setting = result.scalar_one_or_none()
    if at_setting:
        at_setting.value = enabled_at.isoformat() if enabled_at else ""
    else:
        db.add(Settings(key="debug_logging_enabled_at", value=enabled_at.isoformat() if enabled_at else ""))

    await db.commit()
    return enabled_at


def _apply_log_level(debug: bool):
    """Apply log level change to root logger."""
    root_logger = logging.getLogger()
    new_level = logging.DEBUG if debug else logging.INFO

    root_logger.setLevel(new_level)
    for handler in root_logger.handlers:
        handler.setLevel(new_level)

    # Also adjust third-party loggers
    if debug:
        logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
        logging.getLogger("aiosqlite").setLevel(logging.WARNING)
        # httpx/httpcore pinned to WARNING even in debug mode — at DEBUG they log
        # full request URLs, which leak bearer tokens in Discord/generic-webhook URLs.
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("paho.mqtt").setLevel(logging.DEBUG)
    else:
        logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("paho.mqtt").setLevel(logging.WARNING)

    logger.info("Log level changed to %s", "DEBUG" if debug else "INFO")


@router.get("/debug-logging", response_model=DebugLoggingState)
async def get_debug_logging_state(
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
):
    """Get current debug logging state."""
    async with async_session() as db:
        enabled, enabled_at = await _get_debug_setting(db)

    duration = None
    if enabled and enabled_at:
        duration = int((datetime.now(tz=timezone.utc) - enabled_at).total_seconds())

    return DebugLoggingState(
        enabled=enabled,
        enabled_at=enabled_at.isoformat() if enabled_at else None,
        duration_seconds=duration,
    )


@router.post("/debug-logging", response_model=DebugLoggingState)
async def toggle_debug_logging(
    toggle: DebugLoggingToggle,
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    """Enable or disable debug logging."""
    async with async_session() as db:
        enabled_at = await _set_debug_setting(db, toggle.enabled)

    _apply_log_level(toggle.enabled)

    duration = None
    if toggle.enabled and enabled_at:
        duration = int((datetime.now(tz=timezone.utc) - enabled_at).total_seconds())

    return DebugLoggingState(
        enabled=toggle.enabled,
        enabled_at=enabled_at.isoformat() if enabled_at else None,
        duration_seconds=duration,
    )


class LogEntry(BaseModel):
    """A single log entry."""

    timestamp: str
    level: str
    logger_name: str
    message: str


class LogsResponse(BaseModel):
    """Response containing log entries."""

    entries: list[LogEntry]
    total_in_file: int
    filtered_count: int


async def _log_sensitive_strings() -> dict[str, str]:
    """Complete the short DB phase before any file reader starts.

    Never fall back to raw historical text if saved opaque secrets cannot be
    collected. Resolve the current factory at call time (also after restore).
    """
    from backend.app.core.database import async_session as session_factory

    try:
        async with session_factory() as db:
            return await collect_diagnostic_sensitive_strings(db)
    except Exception:
        logger.warning("Log secret collection unavailable", exc_info=True)
        raise HTTPException(503, "Log sanitization is temporarily unavailable") from None


# Sanitizing a whole log runs every redaction regex over every entry: ~1.2 s per MB
# on a desktop CPU, several times that on a NAS or ARM host with DEBUG logging on.
# The support bundle (a tail of up to 10 MB) and the live/archived log downloads
# sanitize the whole thing, so 30 s refused exactly the bundle the time-limit
# message points people to. The interactive viewer keeps its short budget.
_FULL_LOG_WORK_TIMEOUT = 180.0


async def _run_log_file_work(function, *args, timeout=30.0, **kwargs):
    try:
        return await file_work.run(function, *args, timeout=timeout, **kwargs)
    except (LogReadDeadlineExceeded, TimeoutError):
        raise HTTPException(
            503, "Log processing exceeded the time limit. Use a support bundle or narrow your search."
        ) from None
    except LogReadUnavailable:
        raise HTTPException(
            503, "Log reader is busy or temporarily unavailable", headers={"Retry-After": "2"}
        ) from None


# Log line regex pattern: "2024-01-15 10:30:45,123 INFO [module.name] Message here"
LOG_LINE_PATTERN = re.compile(r"^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2},\d{3})\s+(\w+)\s+\[([^\]]+)\]\s+(.*)$")


def _parse_log_line(line: str) -> LogEntry | None:
    """Parse a single log line into a LogEntry."""
    match = LOG_LINE_PATTERN.match(line.strip())
    if match:
        return LogEntry(
            timestamp=match.group(1),
            level=match.group(2),
            logger_name=match.group(3),
            message=match.group(4),
        )
    return None


def _read_log_entries(
    limit: int = 200,
    level_filter: str | None = None,
    search: str | None = None,
    sensitive_strings: dict[str, str] | None = None,
) -> tuple[list[LogEntry], int]:
    """Use the shared historical sanitizer BEFORE search and projection."""
    entries, total = read_log_entries(
        limit, level_filter, search, sensitive_strings, log_file=settings.log_dir / "bamdude.log"
    )
    return [LogEntry(**entry.model_dump()) for entry in entries], total


@router.get("/logs", response_model=LogsResponse)
async def get_logs(
    limit: int = Query(200, ge=1, le=1000, description="Maximum number of entries to return"),
    level: str | None = Query(None, description="Filter by log level (DEBUG, INFO, WARNING, ERROR)"),
    search: str | None = Query(None, description="Search in message or logger name"),
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
    sensitive_strings: dict[str, str] = Depends(_log_sensitive_strings),
):
    """Get recent application log entries with optional filtering."""
    entries, total_lines = await _run_log_file_work(
        _read_log_entries,
        limit=limit,
        level_filter=level,
        search=search,
        sensitive_strings=MappingProxyType(dict(sensitive_strings)),
        timeout=10.0,
    )

    return LogsResponse(
        entries=entries,
        total_in_file=total_lines,
        filtered_count=len(entries),
    )


@router.delete("/logs")
async def clear_logs(
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    """Clear the application log file."""
    log_file = settings.log_dir / "bamdude.log"

    if log_file.exists():
        try:
            # Truncate the file instead of deleting (keeps file handles valid)
            with open(log_file, "w", encoding="utf-8") as f:
                f.write("")
            logger.info("Log file cleared by user")
            return {"message": "Logs cleared successfully"}
        except Exception as e:
            logger.error("Error clearing log file: %s", e, exc_info=True)
            raise HTTPException(status_code=500, detail="Failed to clear logs. Check server logs for details.")

    return {"message": "Log file does not exist"}


# ── Historical log archives (rotated by TimedRotatingFileHandler) ────────────
# The live log is ``bamdude.log``; daily-rotated archives land as
# ``bamdude-YYYY-MM-DD.log`` (custom namer in core/logging_state.py). The
# routes below let an operator list / download / delete those archives
# from the System page UI without shelling into the container.

# Strict pattern — ONLY match the well-formed rotated archive name. Defense
# against path traversal + accidental delete of unrelated files in LOG_DIR.
_ARCHIVE_NAME_RE = re.compile(r"^bamdude-\d{4}-\d{2}-\d{2}\.log$")


class LogArchiveEntry(BaseModel):
    filename: str
    size_bytes: int
    mtime: datetime


class LogArchivesResponse(BaseModel):
    archives: list[LogArchiveEntry]
    current: LogArchiveEntry | None = None


class _LogSnapshotResponse(StreamingResponse):
    """Own the temporary snapshot, including when the client disconnects."""

    def __init__(self, snapshot: BinaryIO, size: int, filename: str = "bamdude.log"):
        self.snapshot = snapshot
        super().__init__(
            iter(lambda: snapshot.read(64 * 1024), b""),
            media_type="text/plain",
            headers={
                "Content-Disposition": build_content_disposition(filename),
                "Content-Length": str(size),
                "Cache-Control": "no-store",
            },
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.snapshot.close()


def download_current_log(
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
    sensitive_strings: dict[str, str] = Depends(_log_sensitive_strings),
):
    """Copy the live log in a worker thread, then stream a finite snapshot.

    Capture the opened file's size so concurrent appends cannot extend the
    download. Close the live handle before any network transfer (especially
    important for Windows rotation). TemporaryFile bounds memory and removes
    the copy on close, even if the response is abandoned before streaming.
    """
    log_dir = settings.log_dir.resolve()
    source_path = log_dir / "bamdude.log"
    if not source_path.resolve().is_relative_to(log_dir):
        raise HTTPException(status_code=403, detail="Path traversal detected")

    snapshot = tempfile.TemporaryFile(mode="w+b")  # noqa: SIM115 — ownership passes to the response
    try:
        with source_path.open("rb") as source:
            size = os.fstat(source.fileno()).st_size
            size = write_sanitized_log_snapshot(source, snapshot, size, sensitive_strings)
        snapshot.seek(0)
        return _LogSnapshotResponse(snapshot, size)
    except BaseException as exc:
        snapshot.close()
        if isinstance(exc, FileNotFoundError):
            raise HTTPException(status_code=404, detail="Current log not found") from exc
        if isinstance(exc, ValueError) and str(exc) == "log_snapshot_changed":
            raise HTTPException(409, "Log was cleared during download. Please retry.") from exc
        if isinstance(exc, OSError):
            logger.warning("Failed to snapshot current log: %s", exc)
            raise HTTPException(status_code=500, detail="Failed to prepare current log download") from exc
        raise


@router.get("/logs/download")
async def download_current_log_response(
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
    sensitive_strings: dict[str, str] = Depends(_log_sensitive_strings),
):
    return await _run_log_file_work(
        download_current_log,
        sensitive_strings=MappingProxyType(dict(sensitive_strings)),
        timeout=_FULL_LOG_WORK_TIMEOUT,
    )


@router.get("/log-archives", response_model=LogArchivesResponse)
async def list_log_archives(
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
):
    """List the live log separately from rotated archives (newest first)."""
    archives: list[LogArchiveEntry] = []
    current: LogArchiveEntry | None = None
    log_dir = settings.log_dir
    if log_dir.is_dir():
        for entry in log_dir.iterdir():
            if not entry.is_file():
                continue
            if entry.name != "bamdude.log" and not _ARCHIVE_NAME_RE.match(entry.name):
                continue
            try:
                stat = entry.stat()
            except OSError:
                continue
            log_entry = LogArchiveEntry(
                filename=entry.name,
                size_bytes=stat.st_size,
                mtime=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
            )
            if entry.name == "bamdude.log":
                current = log_entry
            else:
                archives.append(log_entry)
    archives.sort(key=lambda a: a.filename, reverse=True)
    return LogArchivesResponse(archives=archives, current=current)


def download_log_archive(
    filename: str,
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
    sensitive_strings: dict[str, str] = Depends(_log_sensitive_strings),
):
    """Download a rotated log archive. Filename must match the strict
    ``bamdude-YYYY-MM-DD.log`` pattern (path-traversal guard)."""
    if not _ARCHIVE_NAME_RE.match(filename):
        raise HTTPException(status_code=400, detail="Invalid log archive filename")
    target = (
        settings.log_dir / filename
    )  # SEC-PATH-OK: filename is matched against the strict ^bamdude-\d{4}-\d{2}-\d{2}\.log$ regex + a resolve()/is_relative_to(log_dir) recheck just below
    # Belt-and-braces resolve check — make sure the final path is still
    # under log_dir even after symlink/double-dot expansion.
    try:
        resolved = target.resolve()
        log_dir_resolved = settings.log_dir.resolve()
        if not resolved.is_relative_to(log_dir_resolved):
            raise HTTPException(status_code=403, detail="Path traversal detected")
    except (OSError, ValueError) as e:
        raise HTTPException(status_code=400, detail=f"Invalid path: {e}") from e
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Log archive not found")
    snapshot = tempfile.TemporaryFile(mode="w+b")  # noqa: SIM115 — response owns it
    try:
        with target.open("rb") as source:
            size = write_sanitized_log_snapshot(source, snapshot, os.fstat(source.fileno()).st_size, sensitive_strings)
        snapshot.seek(0)
        return _LogSnapshotResponse(snapshot, size, filename)
    except BaseException:
        snapshot.close()
        raise


@router.get("/log-archives/{filename}/download")
async def download_log_archive_response(
    filename: str,
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
    sensitive_strings: dict[str, str] = Depends(_log_sensitive_strings),
):
    return await _run_log_file_work(
        download_log_archive,
        filename,
        sensitive_strings=MappingProxyType(dict(sensitive_strings)),
        timeout=_FULL_LOG_WORK_TIMEOUT,
    )


@router.delete("/log-archives/{filename}")
async def delete_log_archive(
    filename: str,
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    """Delete a rotated log archive. Same path-traversal guard as the
    download route."""
    if not _ARCHIVE_NAME_RE.match(filename):
        raise HTTPException(status_code=400, detail="Invalid log archive filename")
    target = (
        settings.log_dir / filename
    )  # SEC-PATH-OK: filename is matched against the strict ^bamdude-\d{4}-\d{2}-\d{2}\.log$ regex + a resolve()/is_relative_to(log_dir) recheck just below
    try:
        resolved = target.resolve()
        log_dir_resolved = settings.log_dir.resolve()
        if not resolved.is_relative_to(log_dir_resolved):
            raise HTTPException(status_code=403, detail="Path traversal detected")
    except (OSError, ValueError) as e:
        raise HTTPException(status_code=400, detail=f"Invalid path: {e}") from e
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Log archive not found")
    try:
        target.unlink()
        logger.info("Log archive deleted by user: %s", filename)
        return {"message": f"Deleted {filename}"}
    except OSError as e:
        logger.error("Failed to delete log archive %s: %s", filename, e)
        raise HTTPException(status_code=500, detail=f"Failed to delete: {e}") from e


def _sanitize_path(path: str) -> str:
    """Remove username from paths for privacy."""

    # Replace /home/username/ or /Users/username/ with /home/[user]/
    path = re.sub(r"/home/[^/]+/", "/home/[user]/", path)
    path = re.sub(r"/Users/[^/]+/", "/Users/[user]/", path)
    # Replace /opt/username/ patterns
    path = re.sub(r"/opt/[^/]+/", "/opt/[user]/", path)
    return path


def _detect_docker_network_mode() -> str:
    """The container's network mode as the connection diagnostic reads it:
    "host", "bridge", "macvlan", "ipvlan", "ipvlan_l3" or "unknown".

    This used to be its own copy of the diagnostic's first rule only, so it
    called a macvlan container bridge. Shells out to ``ip``: call it off the
    event loop.
    """
    from backend.app.services.discovery import detect_container_runtime
    from backend.app.services.printer_diagnostic import _detect_container_network_mode

    try:
        return _detect_container_network_mode(detect_container_runtime()) or "unknown"
    except Exception:
        return "unknown"


def _mask_subnet(subnet: str) -> str:
    """Mask the first two octets of a subnet string. e.g. '192.168.1.0/24' -> 'x.x.1.0/24'."""
    try:
        parts = subnet.split(".")
        if len(parts) >= 4:
            parts[0] = "x"
            parts[1] = "x"
            return ".".join(parts)
    except Exception:
        pass
    return subnet


def _anonymize_mqtt_broker(broker: str) -> str:
    """Anonymize MQTT broker address. IPs become [IP], hostnames become *.domain."""
    if not broker:
        return ""
    try:
        ipaddress.ip_address(broker)
        return "[IP]"
    except ValueError:
        # It's a hostname - show *.domain pattern
        parts = broker.split(".")
        if len(parts) >= 2:
            return "*." + ".".join(parts[-2:])
        return broker


async def _check_port(ip: str, port: int, timeout: float = 2.0) -> bool:
    """Test TCP connectivity to ip:port. Returns True if reachable."""
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout=timeout)
        writer.close()
        await writer.wait_closed()
        return True
    except Exception:
        return False


async def _fetch_slicer_health(url: str, timeout: float = 2.0) -> dict | None:
    """Fetch ``/health`` from a slicer sidecar: the CLI version and what the sidecar says of itself.

    Returns ``None`` when ``url`` is empty (so the caller can distinguish
    "not configured" from "unreachable"). Otherwise ``reachable``, the CLI's
    ``version`` and ``slicer_api.sidecar_facts`` (its code version, Node.js and
    commit), each None when it is not known; a sidecar whose slicer does not
    start answers 503 with them, so a JSON body counts whatever its status. The
    slicer-API wrapper labels both sidecars' CLI under
    ``checks.orcaslicer`` regardless of which slicer is actually bundled
    (cosmetic wrapper bug), so we read the version from whichever
    non-``dataPath`` child key exists rather than hardcoding one. This
    lets a bundle reviewer answer "is the user running the image they
    think they are?" without a separate curl (upstream Bambuddy #1312
    follow-up).
    """
    if not url or not url.strip():
        return None
    health_url = url.rstrip("/") + "/health"
    from backend.app.services.slicer_api import sidecar_facts

    try:
        import httpx

        async with httpx.AsyncClient(timeout=timeout, verify=False) as client:  # noqa: S501 — local sidecars often self-signed
            r = await client.get(health_url, follow_redirects=False)
            try:
                data = r.json()
            except Exception:
                data = None
            version = None
            checks = data.get("checks") if isinstance(data, dict) else None
            if isinstance(checks, dict):
                for key, child in checks.items():
                    if key == "dataPath":
                        continue
                    if isinstance(child, dict) and child.get("version"):
                        version = child["version"]
                        break
            return {"reachable": True, "version": version, **sidecar_facts(data)}
    except Exception:
        return {"reachable": False, "version": None, **sidecar_facts(None)}


async def _collect_slicer_api_info() -> dict:
    """Reachability + CLI version for configured slicer-API sidecars.

    Mirrors the URL-resolution precedence used by the real slicer routes
    (``slicer_routing.resolve_slicer``) — DB setting first, falling
    back to ``settings.bambu_studio_api_url`` / ``settings.slicer_api_url``
    which themselves respect the ``BAMBU_STUDIO_API_URL`` / ``SLICER_API_URL``
    env vars and default to ``http://localhost:3001`` / ``:3003``. A
    bundle-time check that only looked at the DB setting would return
    ``null`` for every user who runs the sidecar via env var or on the
    default port — i.e. most of them.

    Reads URLs directly from ``Settings.value`` rather than from
    ``info["settings"]`` (already redacted by the time the integrations
    block runs — ``*_api_url`` matches the ``url`` keyword filter, so
    pinging that value crashes httpx). Upstream Bambuddy #1312 (+ follow-up).

    A slicer chosen from this computer is asked for its state instead of an
    address; its folder stays out of the bundle.
    """
    from backend.app.services.local_slicer.bundle import BundleMismatch, verified_bundle
    from backend.app.services.local_slicer.runtime import local_slicers
    from backend.app.services.slicer_api import REQUIRED_SIDECAR_VERSION
    from backend.app.services.slicer_routing import SLICER_KINDS, slicer_source

    async with async_session() as db:
        sources = {kind: await slicer_source(db, kind) for kind in SLICER_KINDS}
        keys_we_need = (
            "use_slicer_api",
            "preferred_slicer",
            "bambu_studio_api_url",
            "orcaslicer_api_url",
        )
        rows = (await db.execute(select(Settings).where(Settings.key.in_(keys_we_need)))).scalars().all()
        raw = {s.key: (s.value or "") for s in rows}

    bs_db = raw.get("bambu_studio_api_url", "").strip()
    oc_db = raw.get("orcaslicer_api_url", "").strip()
    bs_url = bs_db or (settings.bambu_studio_api_url or "").strip()
    oc_url = oc_db or (settings.slicer_api_url or "").strip()

    bs_health = None if sources["bambu_studio"] == "installed" else await _fetch_slicer_health(bs_url)
    oc_health = None if sources["orcaslicer"] == "installed" else await _fetch_slicer_health(oc_url)

    info = {
        "enabled": (raw.get("use_slicer_api", "false") or "false").lower() == "true",
        "preferred": raw.get("preferred_slicer", ""),
        # URL-source accounting helps triage: was the URL set in the DB,
        # or are we falling through to the env-var / default?
        "bambu_studio_url_source": "db" if bs_db else ("env_or_default" if bs_url else "unset"),
        "orcaslicer_url_source": "db" if oc_db else ("env_or_default" if oc_url else "unset"),
        "bambu_studio_reachable": bs_health.get("reachable") if bs_health else None,
        "orcaslicer_reachable": oc_health.get("reachable") if oc_health else None,
        "bambu_studio_version": bs_health.get("version") if bs_health else None,
        "orcaslicer_version": oc_health.get("version") if oc_health else None,
        # How old the sidecar's image is: the code version it names, the Node.js it
        # runs on and the commit it was built from, beside what this BamDude needs.
        "sidecar_required": str(REQUIRED_SIDECAR_VERSION),
    }
    said = {"bambu_studio": bs_health, "orcaslicer": oc_health}
    for kind, source in sources.items():
        info[f"{kind}_source"] = source
        if source == "installed":
            status = await local_slicers.status(kind)
            info[f"{kind}_version"] = status["version"]
            for fact in ("state", "reason", "checked_version", "restarts"):
                info[f"{kind}_{fact}"] = status[fact]
            said[kind] = status
        for fact in ("sidecar_version", "sidecar_node_version", "sidecar_commit"):
            info[f"{kind}_{fact}"] = said[kind][fact] if said[kind] else None
    if "installed" in sources.values():
        try:
            info["service_version"] = str((await asyncio.to_thread(verified_bundle)).sidecar_version)
        except BundleMismatch as exc:
            info["service_version"] = str(exc)
    return info


def _get_container_memory_limit() -> int | None:
    """Read cgroup memory limit. Returns bytes or None."""
    # cgroup v2
    v2 = Path("/sys/fs/cgroup/memory.max")
    if v2.exists():
        try:
            val = v2.read_text().strip()
            if val != "max":
                return int(val)
        except Exception:
            pass
    # cgroup v1
    v1 = Path("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    if v1.exists():
        try:
            val = int(v1.read_text().strip())
            # Values near page-aligned max (2^63-4096) mean unlimited
            if val < 2**62:
                return val
        except Exception:
            pass
    return None


# Above this RSS the heap census is skipped — see _collect_process_info.
_GC_CENSUS_RSS_LIMIT = 2 * 1024**3


def _collect_process_info() -> dict:
    """Snapshot this process's own resource usage, for reports about it growing.

    A bundle described everything except the process it runs in, so "memory
    climbs over days until the OOM killer fires" arrived with nothing to act on:
    the numbers that name the mechanism only exist while it is happening, and by
    the time anyone asks, the container has been restarted.

    The figures are chosen to separate mechanisms that look identical from
    outside:

    * ``rss_bytes`` vs ``vms_bytes`` — a large virtual size against a modest
      resident one is *address space* (thread stacks, allocator arenas), not a
      heap full of live data. Upstream's reporter read 650 MB RSS / 12.9 GB VMS
      as a leak; it is the opposite conclusion.
    * ``num_threads`` — a leaked MQTT client reconnect leaves a paho network
      thread behind, each reserving its stack. That is what inflates VMS.
    * ``children_by_name`` — the ffmpeg-per-camera-stream leak class, which this
      repo has hit twice (#776, #2675).
    * ``open_files`` / ``connections`` — descriptors held by streams or sockets
      nobody closed.

    **Child command lines are deliberately not recorded, only executable names.**
    An ffmpeg argv here carries the camera URL and with it the camera password —
    the same reasoning as the log sanitiser. The count per name is what
    identifies a leak; the arguments only add risk.

    Every metric is independently best-effort. psutil raises on hardened kernels
    and in restricted containers, and the bundle is *how somebody reports a
    problem in the first place* — it has to be produced even when half the
    numbers are unavailable.

    Lands in both artefacts at once: the downloaded ZIP and the GitHub issue pack
    share :func:`_collect_support_info`, which is the one place they do not
    diverge.
    """
    out: dict = {"file_descriptors": collect_fd_info()}
    try:
        proc = psutil.Process()
    except Exception:
        out["available"] = False
        return out

    out["available"] = True
    try:
        mem = proc.memory_info()
        out["rss_bytes"] = mem.rss
        out["rss_formatted"] = _format_bytes(mem.rss)
        out["vms_bytes"] = mem.vms
        out["vms_formatted"] = _format_bytes(mem.vms)
    except Exception:
        pass
    try:
        out["num_threads"] = proc.num_threads()
    except Exception:
        pass
    try:
        out["uptime_seconds"] = int(time.time() - proc.create_time())
    except Exception:
        pass
    try:
        out["open_files"] = len(proc.open_files())
    except Exception:
        pass
    try:
        out["connections"] = len(proc.net_connections(kind="inet"))
    except Exception:
        pass

    try:
        names: dict[str, int] = {}
        for child in proc.children(recursive=True):
            try:
                names[child.name()] = names.get(child.name(), 0) + 1
            except Exception:
                names["<unknown>"] = names.get("<unknown>", 0) + 1
        out["children_total"] = sum(names.values())
        out["children_by_name"] = dict(sorted(names.items(), key=lambda kv: -kv[1]))
    except Exception:
        pass

    # Live object counts by type, top 15 — the one thing RSS alone cannot say:
    # whether the heap is growing, and with what.
    #
    # Skipped above _GC_CENSUS_RSS_LIMIT. ``gc.get_objects()`` materialises a
    # list of every tracked object, so the census costs most on exactly the
    # process that can least afford it: a bundle generated to diagnose runaway
    # memory must not be the allocation that tips the host over. Everything that
    # actually separates the mechanisms is collected above and unaffected, and
    # the skip is recorded with its reason rather than silently omitted.
    #
    # Measured on this app rather than assumed: 461k tracked objects at 163 MiB
    # RSS cost 175 ms end to end (35 ms to materialise, 140 ms to count). Roughly
    # linear, so the gate caps the worst case at a couple of seconds — tolerable
    # off the event loop, which is where the caller runs it.
    # The start-up heap is frozen (core/process_gc.py) and ``gc.get_objects()`` never lists the
    # frozen generation, so the census counts what the running server created; how much it
    # does not walk is one counter, read whatever the gate below decides.
    out["gc_frozen_objects"] = gc.get_freeze_count()
    rss = out.get("rss_bytes")
    if rss is not None and rss > _GC_CENSUS_RSS_LIMIT:
        out["gc_census"] = (
            f"skipped: process is using {_format_bytes(rss)}, above the "
            f"{_format_bytes(_GC_CENSUS_RSS_LIMIT)} limit for walking the heap"
        )
        return out
    try:
        counts: dict[str, int] = {}
        for obj in gc.get_objects():
            name = type(obj).__name__
            counts[name] = counts.get(name, 0) + 1
        out["gc_tracked_objects"] = sum(counts.values())
        out["gc_top_types"] = dict(sorted(counts.items(), key=lambda kv: -kv[1])[:15])
    except Exception:
        pass

    return out


def _format_bytes(size_bytes: int) -> str:
    """Format bytes into human-readable string."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    if size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


async def _collect_auth_info(db: AsyncSession) -> dict:
    """Auth-related config stored OUTSIDE the settings table.

    The settings passthrough already captures ``ldap_*`` /
    ``advanced_auth_enabled`` etc. The blocks below come from dedicated
    tables the bundle didn't previously surface — every recent SSO / 2FA
    / group bug needed this to triage. Counts and public labels only, no
    secrets (upstream Bambuddy #1312).
    """
    from backend.app.models.api_key import APIKey
    from backend.app.models.group import Group
    from backend.app.models.long_lived_token import LongLivedToken
    from backend.app.models.oidc_provider import OIDCProvider, UserOIDCLink
    from backend.app.models.user_otp_code import UserOTPCode
    from backend.app.models.user_totp import UserTOTP

    now = datetime.now(timezone.utc)
    auth: dict = {}

    # OIDC providers — names are public (login-button labels), no secrets.
    providers = (await db.execute(select(OIDCProvider).order_by(OIDCProvider.id))).scalars().all()
    oidc_list = []
    for p in providers:
        try:
            link_count = (
                await db.execute(select(func.count(UserOIDCLink.id)).where(UserOIDCLink.provider_id == p.id))
            ).scalar() or 0
        except Exception:
            link_count = None
        oidc_list.append(
            {
                "name": p.name,
                "is_enabled": p.is_enabled,
                "scopes": p.scopes,
                "email_claim": p.email_claim,
                "require_email_verified": p.require_email_verified,
                "auto_create_users": p.auto_create_users,
                "auto_link_existing_accounts": p.auto_link_existing_accounts,
                "has_default_group": p.default_group_id is not None,
                "has_icon": bool(p.icon_url),
                "linked_user_count": link_count,
            }
        )
    auth["oidc_providers"] = oidc_list

    # 2FA enrollment — counts only.
    auth["users_with_totp"] = (
        await db.execute(select(func.count(UserTOTP.id)).where(UserTOTP.is_enabled.is_(True)))
    ).scalar() or 0
    auth["email_otp_codes_pending"] = (
        await db.execute(
            select(func.count(UserOTPCode.id)).where(
                UserOTPCode.used.is_(False),
                UserOTPCode.expires_at > now,
            )
        )
    ).scalar() or 0

    # API keys.
    auth["api_keys_total"] = (await db.execute(select(func.count(APIKey.id)))).scalar() or 0
    auth["api_keys_enabled"] = (
        await db.execute(select(func.count(APIKey.id)).where(APIKey.enabled.is_(True)))
    ).scalar() or 0
    auth["api_keys_expired"] = (
        await db.execute(select(func.count(APIKey.id)).where(APIKey.expires_at.is_not(None), APIKey.expires_at < now))
    ).scalar() or 0

    # Long-lived tokens (camera-stream tokens used by kiosks etc.).
    auth["long_lived_tokens_total"] = (await db.execute(select(func.count(LongLivedToken.id)))).scalar() or 0
    auth["long_lived_tokens_active"] = (
        await db.execute(
            select(func.count(LongLivedToken.id)).where(
                LongLivedToken.revoked_at.is_(None),
                LongLivedToken.expires_at > now,
            )
        )
    ).scalar() or 0

    # Retirement facts remain visible even when every administrator opted out
    # of inbox messages. Counts only: no names, hashes or raw credentials.
    from backend.app.services.credential_rollout import status as rollout_status

    auth["credential_rollout"] = await rollout_status(db)
    for label, model in (("api_keys", APIKey), ("long_lived_tokens", LongLivedToken)):
        auth[f"{label}_retired"] = (
            await db.execute(select(func.count(model.id)).where(model.retired_at.is_not(None)))
        ).scalar() or 0
        auth[f"{label}_retired_reasons"] = {
            reason: (await db.execute(select(func.count(model.id)).where(model.retired_reason == reason))).scalar() or 0
            for reason in ("legacy_ownerless_reissue_required", "legacy_credential_reissue_required")
        }

    # Groups — system vs custom split matters for permission triage.
    auth["groups_system"] = (
        await db.execute(select(func.count(Group.id)).where(Group.is_system.is_(True)))
    ).scalar() or 0
    auth["groups_custom"] = (
        await db.execute(select(func.count(Group.id)).where(Group.is_system.is_(False)))
    ).scalar() or 0
    return auth


async def _collect_library_info(db: AsyncSession) -> dict:
    """Library / folder / external / makerworld totals (upstream #1312)."""
    from backend.app.models.external_link import ExternalLink
    from backend.app.models.library import LibraryFile, LibraryFolder

    info: dict = {}
    info["library_files_total"] = (
        await db.execute(select(func.count(LibraryFile.id)).where(LibraryFile.deleted_at.is_(None)))
    ).scalar() or 0
    info["library_files_in_trash"] = (
        await db.execute(select(func.count(LibraryFile.id)).where(LibraryFile.deleted_at.is_not(None)))
    ).scalar() or 0
    info["library_folders_total"] = (await db.execute(select(func.count(LibraryFolder.id)))).scalar() or 0
    info["external_folders_total"] = (
        await db.execute(select(func.count(LibraryFolder.id)).where(LibraryFolder.is_external.is_(True)))
    ).scalar() or 0
    info["external_links_total"] = (await db.execute(select(func.count(ExternalLink.id)))).scalar() or 0
    # MakerWorld imports are LibraryFile rows with source_type='makerworld'.
    info["makerworld_imports_total"] = (
        await db.execute(
            select(func.count(LibraryFile.id)).where(
                LibraryFile.deleted_at.is_(None),
                LibraryFile.source_type == "makerworld",
            )
        )
    ).scalar() or 0
    return info


async def _collect_inventory_info(db: AsyncSession) -> dict:
    """Spool / k-profile totals (upstream #1312)."""
    from backend.app.models.spool import Spool
    from backend.app.models.spool_k_profile import SpoolKProfile
    from backend.app.models.spoolman_k_profile import SpoolmanKProfile

    return {
        "spools_internal": (await db.execute(select(func.count(Spool.id)))).scalar() or 0,
        "k_profiles_internal": (await db.execute(select(func.count(SpoolKProfile.id)))).scalar() or 0,
        "k_profiles_spoolman": (await db.execute(select(func.count(SpoolmanKProfile.id)))).scalar() or 0,
    }


async def _collect_queue_info(db: AsyncSession, roster: "_SupportRoster | None" = None) -> dict:
    """Print-queue health: pending count + oldest pending age (upstream #1312).

    ``roster`` is the artifact's own: its queue rows and its index, so a queue row names the machine the printers
    section names by the same index (spec gh109-o2 r2 R2). Without one (a caller of its own) it is read here."""
    from backend.app.models.print_queue import PrintQueueItem

    info: dict = {}
    info["pending_total"] = (
        await db.execute(select(func.count(PrintQueueItem.id)).where(PrintQueueItem.status == "pending"))
    ).scalar() or 0
    info["manual_start_pending"] = (
        await db.execute(
            select(func.count(PrintQueueItem.id)).where(
                PrintQueueItem.status == "pending",
                PrintQueueItem.manual_start.is_(True),
            )
        )
    ).scalar() or 0
    oldest = (
        await db.execute(select(func.min(PrintQueueItem.created_at)).where(PrintQueueItem.status == "pending"))
    ).scalar()
    if oldest is not None:
        if oldest.tzinfo is None:
            oldest = oldest.replace(tzinfo=timezone.utc)
        info["oldest_pending_age_seconds"] = int((datetime.now(timezone.utc) - oldest).total_seconds())
    else:
        info["oldest_pending_age_seconds"] = None

    # Per-printer breakdown. The totals above cannot say WHICH printer is stuck,
    # and ``PrinterQueue.status`` is the claim that serialises tier 1 — a queue
    # reading ``printing`` with nothing running is the shape of a lost claim.
    # ``is_paused`` is the operator's own switch and is orthogonal to it: a
    # printer can be ``printing`` and paused at once.
    #
    # ⚠️ Keyed on the same anonymous 1-based index as ``info["printers"]``, so
    # the two can be read side by side without either carrying a name.
    if roster is None:
        roster = await _capture_support_roster(db)
    info["per_printer"] = [
        {
            "index": roster.index_of[printer_id],
            "queue_status": status,
            "paused": paused,
            "pending": pending,
        }
        for printer_id, status, paused, pending in roster.queues
    ]

    # Auto-queue was invisible here, so the bundle inherited the same undercount
    # the queue UI used to have: work waiting in the distributor counted as no
    # work at all.
    from backend.app.models.auto_queue import AutoQueueItem

    by_status = dict(
        (
            await db.execute(select(AutoQueueItem.status, func.count(AutoQueueItem.id)).group_by(AutoQueueItem.status))
        ).all()
    )
    info["auto_queue"] = {
        "pending": by_status.get("pending", 0),
        "assigned": by_status.get("assigned", 0),
        "by_status": by_status,
    }
    return info


async def _collect_maintenance_info(db: AsyncSession) -> dict:
    """Maintenance schedule totals (upstream #1312)."""
    from backend.app.models.maintenance import PrinterMaintenance

    return {
        "items_total": (await db.execute(select(func.count(PrinterMaintenance.id)))).scalar() or 0,
        "items_enabled": (
            await db.execute(select(func.count(PrinterMaintenance.id)).where(PrinterMaintenance.enabled.is_(True)))
        ).scalar()
        or 0,
    }


async def _collect_git_backup_info(db: AsyncSession) -> dict:
    """Git-backup configs: count per provider + recent-failure indicator.

    BamDude's ``GitBackupConfig`` supports GitHub / GitLab / Gitea /
    Forgejo (broader than upstream's GitHub-only model), so the provider
    histogram naturally covers all four (upstream #1312).
    """
    from backend.app.models.git_backup import GitBackupConfig

    rows = (await db.execute(select(GitBackupConfig))).scalars().all()
    providers_used: dict[str, int] = {}
    last_failure_count = 0
    schedule_enabled_count = 0
    blocked_by_reason: dict[str, int] = {}
    from backend.app.services.git_backup_approval import approval_reason

    for cfg in rows:
        providers_used[cfg.provider] = providers_used.get(cfg.provider, 0) + 1
        if cfg.last_backup_status == "failed":
            last_failure_count += 1
        if cfg.schedule_enabled:
            schedule_enabled_count += 1
        reason = await approval_reason(db, cfg) if cfg.enabled else None
        if reason:
            blocked_by_reason[reason] = blocked_by_reason.get(reason, 0) + 1
    return {
        "configs_total": len(rows),
        "providers_used": providers_used,
        "schedule_enabled_count": schedule_enabled_count,
        "last_failure_count": last_failure_count,
        "blocked_count": sum(blocked_by_reason.values()),
        "blocked_by_reason": blocked_by_reason,
    }


async def _print_state_access(request: Request | None, creds) -> tuple[bool, frozenset | None]:
    """Whether this caller may read the print-state section, and which printers: the gates Info and Health ask.

    Without request credentials (an internal call) nobody is authorised, so nothing is included.
    """
    from backend.app.api.routes.print_state_recovery import READ
    from backend.app.core.printer_scope import request_printer_scope

    if not isinstance(creds, RequestCredentials):
        return False, None
    for gate in READ:
        if not await creds.allows(gate):
            return False, None
    return True, request_printer_scope(request) if request is not None else None


@dataclass(frozen=True)
class _SupportRoster:
    """The printers of ONE support artifact, read once (spec gh109-o2 r2 R1/R2).

    Every section that names a printer asks this, never its own list: the
    index is the printer's place among these rows ordered by id, from 1, and
    the same machine carries it in every section and file. ``states`` are the
    status objects of one ``get_all_statuses`` read taken with the roster --
    a printer re-added under the same id afterwards has another client and
    another object, so nothing looked up by id later can lend its telemetry
    to the old index. Request-local; never serialised, never cached.

    Not an atomic snapshot: probes read the network at their own moment, and
    on PostgreSQL (READ COMMITTED) the membership may move between the roster
    and the queue SELECT even inside one short session -- a residual the
    artifact does not claim to close.
    """

    printers: tuple
    index_of: MappingProxyType
    states: MappingProxyType
    #: ``(printer_id, status, is_paused, pending)`` of each printer's queue row, read right after the roster.
    queues: tuple


async def _capture_support_roster(db: AsyncSession | None = None) -> _SupportRoster:
    """Read the roster and its queue rows in one short session, before any network probe.

    ``db`` is a caller's session to read in; without one a short session of its own is opened and closed."""
    if db is None:
        async with async_session() as own:
            return await _capture_support_roster(own)

    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.models.printer_queue import PrinterQueue

    printers = tuple((await db.execute(select(Printer).order_by(Printer.id))).scalars().all())
    states = printer_manager.get_all_statuses()
    rows = (await db.execute(select(PrinterQueue))).scalars().all()
    pending = dict(
        (
            await db.execute(
                select(PrintQueueItem.queue_id, func.count(PrintQueueItem.id))
                .where(PrintQueueItem.status == "pending")
                .group_by(PrintQueueItem.queue_id)
            )
        ).all()
    )
    index_of = {printer.id: position for position, printer in enumerate(printers, start=1)}
    return _SupportRoster(
        printers=printers,
        index_of=MappingProxyType(index_of),
        states=MappingProxyType({pid: states[pid] for pid in index_of if pid in states}),
        queues=tuple(
            (row.printer_id, row.status, bool(row.is_paused), pending.get(row.id, 0))
            for row in rows
            if row.printer_id in index_of
        ),
    )


#: What the indices of an artifact mean, written into it: reports from before this carried none, and their
#: positions were never proven to name one machine (spec gh109-o2 r2 R3).
_PRINTER_INDEX_MEANING = {
    "version": 1,
    "meaning": "1-based place of the printer among this artifact's printers ordered by id; "
    "the same machine in every section and file of this artifact only",
}


def database_mode() -> str:
    """How this install keeps its database: what the report's environment questions cannot see from the outside."""
    from backend.app.core.db_dialect import is_postgres

    if settings.embedded_postgres:
        return "embedded_service" if settings.embedded_pg_external_service else "embedded_child"
    return "external_postgres" if is_postgres() else "sqlite"


async def _collect_support_info(*, print_state_scope=None, include_print_state: bool = False) -> dict:
    """Collect all support information. The print-state section is included only for a caller with its read
    rights (``include_print_state``), narrowed to its printers (``print_state_scope``)."""
    info, _roster = await _build_support_info(
        print_state_scope=print_state_scope, include_print_state=include_print_state
    )
    return info


async def _build_support_info(*, print_state_scope=None, include_print_state: bool = False):
    """The support info and the roster it was built from (the ZIP names its files after the same roster)."""
    from backend.app.services.farm_startup_guard import farm_startup_guard

    roster = await _capture_support_roster()
    # Reachability before any session opens: a network round trip has no business inside a read transaction.
    reachable_results = await asyncio.gather(
        *(_check_port(p.ip_address, 8883) for p in roster.printers), return_exceptions=True
    )
    in_docker = is_running_in_docker()

    from backend.app.core.install_id import get_install_id

    info = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "printer_index": dict(_PRINTER_INDEX_MEANING),
        "app": {
            "version": APP_VERSION,
            "debug_mode": settings.debug,
            # Anonymous install id — lets a bug report / support bundle be
            # correlated with this install's telemetry. Not linked to identity.
            "install_id": get_install_id(),
        },
        "system": {
            "platform": platform.system(),
            "platform_release": platform.release(),
            "platform_version": platform.version(),
            "architecture": platform.machine(),
            "python_version": platform.python_version(),
        },
        "environment": {
            "docker": in_docker,
            # Named beside the Docker flag: a Podman or LXC bundle carried
            # `"docker": false` and nothing else, which reads as bare metal
            # (upstream #3092).
            "container_runtime": detect_container_runtime(),
            "data_dir": _sanitize_path(str(settings.base_dir)),
            "log_dir": _sanitize_path(str(settings.log_dir)),
            "timezone": os.environ.get("TZ", ""),
            "database_mode": database_mode(),
        },
        "database": {},
        "printers": [],
        "settings": {},
        # BamDude's own footprint. The only thing that makes a "memory grows
        # over days" report triageable from the bundle rather than a round trip
        # of shell commands. Off the event loop: the heap census walks every
        # tracked object, and a bundle request must not stall MQTT status ingest
        # while it does.
        "process": await asyncio.to_thread(_collect_process_info),
        "farm_startup": farm_startup_guard.status(),
    }

    # Docker-specific info
    if in_docker:
        try:
            mem_limit = _get_container_memory_limit()
            info["docker"] = {
                "container_memory_limit_bytes": mem_limit,
                "container_memory_limit_formatted": _format_bytes(mem_limit) if mem_limit else None,
                "network_mode_hint": await asyncio.to_thread(_detect_docker_network_mode),
            }
        except Exception:
            logger.debug("Failed to collect Docker info", exc_info=True)

    async with async_session() as db:
        # Database stats
        result = await db.execute(select(func.count(PrintArchive.id)))
        info["database"]["archives_total"] = result.scalar() or 0

        result = await db.execute(select(func.count(PrintArchive.id)).where(PrintArchive.status == "completed"))
        info["database"]["archives_completed"] = result.scalar() or 0

        result = await db.execute(select(func.count(Printer.id)))
        info["database"]["printers_total"] = result.scalar() or 0

        result = await db.execute(select(func.count(Spool.id)))
        info["database"]["spools_total"] = result.scalar() or 0

        result = await db.execute(select(func.count(Project.id)))
        info["database"]["projects_total"] = result.scalar() or 0

        result = await db.execute(select(func.count(SmartPlug.id)))
        info["database"]["smart_plugs_total"] = result.scalar() or 0

        # Printer info (anonymized - no names, IPs, or serials), from the artifact's one roster: its index and
        # the state captured with it (spec gh109-o2 r2 R1).
        printers = roster.printers
        statuses = roster.states

        # Obico per-printer enablement (upstream Bambuddy #1312). The
        # ``obico_enabled_printers`` setting is a JSON id list; an empty /
        # absent value means "all printers" (mirrors obico_detection.py).
        # Read straight from Settings — ``info["settings"]`` isn't populated
        # until later in this function (the passthrough block runs after
        # the printers loop).
        obico_global = False
        obico_printer_ids: set[int] | None = None
        try:
            obico_rows = (
                (
                    await db.execute(
                        select(Settings).where(Settings.key.in_(("obico_enabled", "obico_enabled_printers")))
                    )
                )
                .scalars()
                .all()
            )
            obico_raw = {s.key: (s.value or "") for s in obico_rows}
            obico_global = obico_raw.get("obico_enabled", "false").lower() == "true"
            raw_ids = obico_raw.get("obico_enabled_printers", "")
            if raw_ids:
                obico_printer_ids = set(json.loads(raw_ids))
        except Exception:
            obico_printer_ids = None

        for i, printer in enumerate(printers):
            state = statuses.get(printer.id)
            reachable = reachable_results[i] if not isinstance(reachable_results[i], Exception) else False

            # Count AMS units and trays from raw_data
            ams_unit_count = 0
            ams_tray_count = 0
            has_vt_tray = False
            if state:
                ams_data = state.raw_data.get("ams")
                if isinstance(ams_data, list):
                    ams_units = ams_data
                elif isinstance(ams_data, dict) and "ams" in ams_data:
                    ams_units = ams_data["ams"] if isinstance(ams_data["ams"], list) else []
                else:
                    ams_units = []
                ams_unit_count = len(ams_units)
                for unit in ams_units:
                    trays = unit.get("tray", [])
                    ams_tray_count += len([t for t in trays if t.get("tray_type")])
                has_vt_tray = bool(state.raw_data.get("vt_tray"))

            info["printers"].append(
                {
                    "index": roster.index_of[printer.id],
                    "model": printer.model or "Unknown",
                    "nozzle_count": printer.nozzle_count,
                    "is_active": printer.is_active,
                    # Soft-retire (m105). An archived printer is excluded from
                    # every availability query, and without this it looked like
                    # any other idle machine in the bundle.
                    "archived": printer.archived,
                    # The gates that stop a queue. ``awaiting_plate_clear`` is
                    # persistent and survives restarts; it is what stalled the
                    # farm in issue #21, where triage came down to a guess
                    # because the bundle carried 19 fields and not this one.
                    # ``require_plate_clear`` is what makes it readable —
                    # waiting with the requirement off is a different bug from
                    # waiting with it on.
                    "awaiting_plate_clear": printer.awaiting_plate_clear,
                    "require_plate_clear": printer.require_plate_clear,
                    # Half the queue logic branches on this.
                    "swap_mode_enabled": printer.swap_mode_enabled,
                    # The global stagger setting already shipped; the
                    # per-printer one did not, so a farm that staggers looked
                    # exactly like one that does not.
                    "stagger_interval_minutes": printer.stagger_interval_minutes,
                    "stagger_load": printer.stagger_load,
                    "mqtt_connected": state.connected if state else False,
                    "state": state.state if state else "unknown",
                    "firmware_version": state.firmware_version if state else None,
                    "wifi_signal": state.wifi_signal if state else None,
                    "reachable": bool(reachable),
                    "ams_unit_count": ams_unit_count,
                    "ams_tray_count": ams_tray_count,
                    "has_vt_tray": has_vt_tray,
                    "external_camera_configured": bool(printer.external_camera_url),
                    # The printer's own opt-out of "light while the camera is in use". The farm toggles
                    # (``camera_light_auto``, ``camera_light_auto_obico``) are settings rows and ride the
                    # settings section; without this half "the light never comes on here" was a guess.
                    "camera_light_excluded": printer.camera_light_auto == "off",
                    "plate_detection_enabled": printer.plate_detection_enabled,
                    # Obico AI failure detection on this printer: global flag
                    # AND (all-printers OR this printer in the id list) (#1312).
                    "obico_enabled": obico_global and (obico_printer_ids is None or printer.id in obico_printer_ids),
                    "hms_error_count": len(state.hms_errors) if state else 0,
                    "developer_mode": state.developer_mode if state else None,
                    "nozzle_rack_count": len(state.nozzle_rack) if state else 0,
                }
            )

        # Virtual printers
        try:
            from backend.app.models.virtual_printer import VirtualPrinter
            from backend.app.services.virtual_printer import VIRTUAL_PRINTER_MODELS, virtual_printer_manager

            result = await db.execute(select(VirtualPrinter).order_by(VirtualPrinter.id))
            vps = result.scalars().all()
            info["virtual_printers"] = []
            for vp in vps:
                instance = virtual_printer_manager.get_instance(vp.id)
                status = instance.get_status() if instance else None
                model_code = vp.model or "C12"
                info["virtual_printers"].append(
                    {
                        "index": vp.id,
                        "enabled": vp.enabled,
                        "mode": vp.mode,
                        "model": model_code,
                        "model_name": VIRTUAL_PRINTER_MODELS.get(model_code, model_code),
                        "has_target_printer": vp.target_printer_id is not None,
                        "has_bind_ip": bool(vp.bind_ip),
                        "running": status.get("running", False) if status else False,
                        "pending_files": status.get("pending_files", 0) if status else 0,
                    }
                )
        except Exception:
            logger.debug("Failed to collect virtual printer info", exc_info=True)

        # All settings — sensitive values get redacted, non-sensitive pass through.
        # Keeping the key + [REDACTED] (instead of the old skip-silently behaviour)
        # means new feature-flags are visible in support bundles without needing
        # code changes, and the operator can tell at a glance whether a setting
        # was configured vs. simply missing.
        result = await db.execute(select(Settings))
        all_settings = result.scalars().all()
        for s in all_settings:
            if is_sensitive_setting(s.key):
                info["settings"][s.key] = "[REDACTED]" if s.value else ""
            else:
                info["settings"][s.key] = s.value

        # Notification providers (anonymized - type/enabled/error status only)
        try:
            result = await db.execute(select(NotificationProvider))
            providers = result.scalars().all()
            info["integrations"] = info.get("integrations", {})
            info["integrations"]["notification_providers"] = [
                {
                    "type": p.provider_type,
                    "enabled": p.enabled,
                    "has_last_error": bool(p.last_error),
                }
                for p in providers
            ]
        except Exception:
            logger.debug("Failed to collect notification provider info", exc_info=True)

        # Database health. PRAGMA is SQLite's; on PostgreSQL it is a syntax error,
        # so those bundles carried no section at all, only a DEBUG traceback.
        try:
            from backend.app.core.db_dialect import is_postgres

            if is_postgres():
                server_version = (await db.execute(text("SHOW server_version"))).scalar()
                pg_size = (await db.execute(text("SELECT pg_database_size(current_database())"))).scalar()
                info["database_health"] = {
                    "backend": "postgresql",
                    "server_version": server_version,
                    "db_size_bytes": pg_size,
                }
            else:
                result = await db.execute(text("PRAGMA journal_mode"))
                journal_mode = result.scalar()
                result = await db.execute(text("PRAGMA quick_check"))
                quick_check = result.scalar()

                # ⚠️ ``bamdude.db``. This statted the pre-rename name, so every
                # bundle since has reported a 0-byte database — which reads as a
                # healthy empty one rather than as "we did not look".
                db_path = settings.base_dir / "bamdude.db"
                db_size = db_path.stat().st_size if db_path.exists() else 0
                wal_path = settings.base_dir / "bamdude.db-wal"
                wal_size = wal_path.stat().st_size if wal_path.exists() else 0

                info["database_health"] = {
                    "backend": "sqlite",
                    "journal_mode": journal_mode,
                    "quick_check": quick_check,
                    "db_size_bytes": db_size,
                    "wal_size_bytes": wal_size,
                }
        except Exception:
            logger.debug("Failed to collect database health info", exc_info=True)

    # Feature-table diagnostics (upstream Bambuddy #1312). Each opens its
    # own session and is best-effort — one feature's collector failing
    # never blanks the rest of the bundle.
    try:
        async with async_session() as auth_db:
            info["auth"] = await _collect_auth_info(auth_db)
    except Exception:
        logger.debug("Failed to collect auth info", exc_info=True)
    try:
        async with async_session() as lib_db:
            info["library"] = await _collect_library_info(lib_db)
    except Exception:
        logger.debug("Failed to collect library info", exc_info=True)
    try:
        async with async_session() as inv_db:
            info["inventory"] = await _collect_inventory_info(inv_db)
    except Exception:
        logger.debug("Failed to collect inventory info", exc_info=True)
    try:
        async with async_session() as q_db:
            info["queue"] = await _collect_queue_info(q_db, roster)
    except Exception:
        logger.debug("Failed to collect queue info", exc_info=True)
    try:
        async with async_session() as m_db:
            info["maintenance"] = await _collect_maintenance_info(m_db)
    except Exception:
        logger.debug("Failed to collect maintenance info", exc_info=True)

    # Integrations (lazy imports to avoid circular dependencies)
    info.setdefault("integrations", {})

    # Spoolman
    try:
        from backend.app.services.spoolman import get_spoolman_client

        client = await get_spoolman_client()
        if client:
            reachable = await client.health_check()
            info["integrations"]["spoolman"] = {"enabled": True, "reachable": reachable}
        else:
            info["integrations"]["spoolman"] = {"enabled": False, "reachable": False}
    except Exception:
        logger.debug("Failed to collect Spoolman info", exc_info=True)

    # MQTT relay
    try:
        from backend.app.services.mqtt_relay import mqtt_relay

        status = mqtt_relay.get_status()
        info["integrations"]["mqtt_relay"] = {
            "enabled": status.get("enabled", False),
            "connected": status.get("connected", False),
            "broker": _anonymize_mqtt_broker(status.get("broker", "")),
            "port": status.get("port", 0),
            "topic_prefix": status.get("topic_prefix", ""),
        }
    except Exception:
        logger.debug("Failed to collect MQTT relay info", exc_info=True)

    # Home Assistant (check ha_enabled setting)
    try:
        info["integrations"]["homeassistant"] = {
            "enabled": info["settings"].get("ha_enabled", "false").lower() == "true",
        }
    except Exception:
        logger.debug("Failed to collect Home Assistant info", exc_info=True)

    # Slicer-API sidecar — reachability + CLI version per slicer. Triaging
    # slicer-bundle / slice failures (e.g. #1312's "Name cannot be empty",
    # which traced to a sidecar image pre-dating an endpoint) needs to know
    # which image the operator is actually running. Reads URLs straight from
    # Settings (not info["settings"], which has already redacted the ``url``
    # keyword) and mirrors the route's DB → env-default URL precedence so
    # the bundle reflects what the running app resolves at request time.
    try:
        info["integrations"]["slicer_api"] = await _collect_slicer_api_info()
    except Exception:
        logger.debug("Failed to collect slicer-API info", exc_info=True)

    # Git-backup configs (GitHub / GitLab / Gitea / Forgejo) — provider
    # histogram + recent-failure indicator (upstream Bambuddy #1312).
    try:
        async with async_session() as gb_db:
            info["integrations"]["git_backup"] = await _collect_git_backup_info(gb_db)
    except Exception:
        logger.debug("Failed to collect git-backup info", exc_info=True)

    # Dependencies
    try:
        dep_packages = [
            "fastapi",
            "uvicorn",
            "pydantic",
            "sqlalchemy",
            "paho-mqtt",
            "psutil",
            "httpx",
            "aiofiles",
            "cryptography",
            "opencv-python-headless",
            "numpy",
        ]
        info["dependencies"] = {}
        for pkg in dep_packages:
            try:
                info["dependencies"][pkg] = importlib.metadata.version(pkg)
            except importlib.metadata.PackageNotFoundError:
                info["dependencies"][pkg] = None
    except Exception:
        logger.debug("Failed to collect dependency info", exc_info=True)

    # Log file info
    try:
        log_file = settings.log_dir / "bamdude.log"
        if log_file.exists():
            size = log_file.stat().st_size
            info["log_file"] = {
                "size_bytes": size,
                "size_formatted": _format_bytes(size),
            }
        else:
            info["log_file"] = {"size_bytes": 0, "size_formatted": "0 B"}
    except Exception:
        logger.debug("Failed to collect log file info", exc_info=True)

    # Network interfaces (subnets with first two octets masked)
    try:
        interfaces = get_network_interfaces()
        info["network"] = {
            "interface_count": len(interfaces),
            "interfaces": [{"name": iface["name"], "subnet": _mask_subnet(iface["subnet"])} for iface in interfaces],
        }
    except Exception:
        logger.debug("Failed to collect network info", exc_info=True)

    # WebSocket connections
    try:
        info["websockets"] = {
            "active_connections": len(ws_manager.active_connections),
        }
    except Exception:
        logger.debug("Failed to collect WebSocket info", exc_info=True)

    # Active diagnostics — per-printer connection check, per-VP setup check,
    # and the log-health scan. These all surface in the UI today (System page +
    # bug-report bubble) but were never persisted into what the maintainer
    # receives, so a "looks broken in BamDude" report arrived with no
    # actionable signal beyond raw logs. The snapshot helper is fail-soft per
    # probe and bounded by a per-probe wall-clock cap, so a hung interface
    # adds at most ~15 s to bundle generation regardless of fleet size (probes
    # run concurrently).
    try:
        from backend.app.services.diagnostic_snapshot import collect_diagnostic_snapshot

        async with async_session() as db:
            info["diagnostics"] = await collect_diagnostic_snapshot(
                db,
                print_state_scope=print_state_scope,
                include_print_state=include_print_state,
                printers=roster.printers,
                index_of=roster.index_of,
            )
    except Exception:
        logger.warning("Failed to collect diagnostic snapshot", exc_info=True)

    return info, roster


def _sanitize_log_content(content: str, sensitive_strings: dict[str, str] | None = None) -> str:
    """Remove sensitive data from log content — see ``log_reader.sanitize_log_content``.

    This used to be a byte-identical copy of that function, and the duplication
    was live: the support bundle (three call sites below) went through *this*
    one, while the log-health scanner went through the other. Adding the LDAP-DN
    pattern for #2681 to only one of them would have left the bundle — the file a
    user actually emails us — still carrying the DN, which is the entire point of
    that redaction. Kept as a thin alias rather than deleted so the call sites and
    their tests keep their local name.
    """
    return sanitize_log_content(content, sensitive_strings)


async def _get_recent_sanitized_logs(max_lines: int = 200) -> str:
    """The newest N logical entries, without blocking the event loop."""
    values = MappingProxyType(dict(await _log_sensitive_strings()))
    content = await _run_log_file_work(
        read_sanitized_log_tail,
        settings.log_dir / "bamdude.log",
        values,
        max_entries=max_lines,
    )
    return content.decode("utf-8")


# Top-level push_status keys that carry user-private data (filenames, cloud IDs).
# Dropped from the bundled per-printer snapshot. Keep print.cfg / print.option /
# ams / vt_tray / vir_slot / mapping — those are the fields that make the
# snapshot worth shipping (per-model AMS research, tray-shape / VP regressions).
_RAW_DATA_DROP_KEYS = frozenset(
    {
        "subtask_name",
        "gcode_file",
        "gcode_file_prepare_percent",
        "subtask_id",
        "task_id",
        "project_id",
        "gcode_state",  # not sensitive, but mirrors current_print which we strip
        "design_id",
        "profile_id",
        "model_id",
    }
)


def _redact_raw_push_status(raw: dict) -> dict:
    """Strip user-private keys from a cached push_status snapshot.

    Drops :data:`_RAW_DATA_DROP_KEYS` anywhere in the tree, then rewrites every
    ``net.info[*].ip`` to ``0.0.0.0`` (mirrors the VP-bridge LAN-topology leak
    fix #1429 — the same field exposes the printer's local IP + gateway/peers).
    Returns a NEW dict; the live ``state.raw_data`` is never mutated.
    """
    if not isinstance(raw, dict):
        return {}

    def _walk(value):
        if isinstance(value, dict):
            return {k: _walk(v) for k, v in value.items() if k not in _RAW_DATA_DROP_KEYS}
        if isinstance(value, list):
            return [_walk(v) for v in value]
        return value

    out = _walk(raw)

    net = out.get("net")
    if isinstance(net, dict):
        info_list = net.get("info")
        if isinstance(info_list, list):
            net["info"] = [
                ({**entry, "ip": "0.0.0.0"} if isinstance(entry, dict) and "ip" in entry else entry)  # nosec B104
                for entry in info_list
            ]

    return out


def _restore_bundle_model(source: dict, sanitized: dict, field: str, sensitive_strings: dict[str, str]) -> None:
    model = source.get(field)
    if isinstance(model, str) and model in _BUNDLE_MODEL_NAMES and sanitized.get(field) != model:
        # Catalog labels are public in these typed fields. Ignore printer
        # names here, including short names inside a longer label (A1 Mini).
        other_values = {value: label for value, label in sensitive_strings.items() if label != "[PRINTER]"}
        sanitized[field] = sanitize_log_content(model, other_values)


async def _stream_pack(pack) -> AsyncIterator[bytes]:
    """Stream the pack's file and remove its directory when the response ends — sent, failed or abandoned."""
    from backend.app.services.support_pack import discard

    try:
        with pack.path.open("rb") as stream:
            while chunk := await asyncio.to_thread(stream.read, 1024 * 1024):
                yield chunk
    finally:
        discard(pack)


class _PackResponse(StreamingResponse):
    """Own the pack's directory, including when the client leaves before the body starts.

    The generator's ``finally`` covers a stream that began; a response cancelled
    or failed before its first chunk never starts the generator, so the
    response itself removes the directory (``discard`` is idempotent).
    """

    def __init__(self, pack, filename: str):
        self.pack = pack
        super().__init__(
            _stream_pack(pack),
            media_type="application/zip",
            headers={"Content-Disposition": build_content_disposition(filename), "Content-Length": str(pack.size)},
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        from backend.app.services.support_pack import discard

        try:
            await super().__call__(scope, receive, send)
        finally:
            discard(self.pack)


def _bundle_response(pack, filename: str) -> StreamingResponse:
    return _PackResponse(pack, filename)


async def require_debug_logging() -> None:
    """A bundle (download or job) is built only while debug logging is on: it is the log that matters."""
    async with async_session() as db:
        enabled, _enabled_at = await _get_debug_setting(db)
    if not enabled:
        raise HTTPException(
            status_code=400,
            detail="Debug logging must be enabled before generating a support bundle. "
            "Please enable debug logging, reproduce the issue, then generate the bundle.",
        )


def requested_mqtt_printer_ids(raw: str) -> list[int]:
    """The printers whose MQTT recording a bundle attaches: a comma-separated list, anything unparseable ignored.

    Not a 400: a bad query parameter must not stand between somebody and their
    support bundle. The printer-scope gate already read the same list.
    """
    return [int(token) for token in (t.strip() for t in raw.split(",")) if token.isdigit()]


def bundle_filename() -> str:
    return f"bamdude-support-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"


@router.get("/bundle")
async def generate_support_bundle(
    request: Request = None,
    mqtt_printer_ids: str = "",
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Generate a support bundle ZIP file for issue reporting, in one request.

    The same pack the bug report uploads (``services/support_pack.py``): sanitized
    support info, push statuses and the last 24 hours of log. ``mqtt_printer_ids``
    is a comma-separated list of printers whose MQTT recording should be attached.
    Empty by default and never implied: those files are the only unsanitised thing
    this ZIP can contain, and only the manual download may carry them.

    Kept for API clients. The page builds the bundle as a download job
    (``POST /support/bundle-jobs``): a build of minutes held in one request is cut
    by a reverse proxy's timeout.
    """
    from backend.app.services.support_pack import PackBusy, build_support_pack

    await require_debug_logging()
    allowed, scope = await _print_state_access(request, creds)
    requested_mqtt_ids = requested_mqtt_printer_ids(mqtt_printer_ids)

    try:
        # No ZIP cap here: the relay's limit is the upload's, and the log window's raw cap still bounds this one.
        pack = await build_support_pack(
            purpose="download",
            print_state_allowed=allowed,
            print_state_scope=scope,
            mqtt_printer_ids=requested_mqtt_ids,
            max_zip_bytes=None,
        )
    except PackBusy:
        raise HTTPException(
            503, "Log reader is busy or temporarily unavailable", headers={"Retry-After": "5"}
        ) from None
    except LogReadDeadlineExceeded:
        raise HTTPException(503, "Building the support bundle took too long. Try again later.") from None

    filename = bundle_filename()
    logger.info("Generated support bundle: %s", filename)
    return _bundle_response(pack, filename)


async def init_debug_logging():
    """Initialize debug logging state from database on startup."""
    try:
        async with async_session() as db:
            enabled, _ = await _get_debug_setting(db)

            if enabled:
                _apply_log_level(True)
                logger.info("Debug logging restored from previous session")
    except Exception as e:
        logger.warning("Could not restore debug logging state: %s", e)
