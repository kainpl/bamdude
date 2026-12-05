"""In-app bug report — collects debug logs + screenshot + support info, posts to relay."""

import logging
import platform
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes.support import (
    _apply_log_level,
    _collect_support_info,
    _get_debug_setting,
    _get_recent_sanitized_logs,
    _set_debug_setting,
    database_mode,
)
from backend.app.core.auth import RequestCredentials, RequirePermission, request_credentials
from backend.app.core.database import async_session, get_db
from backend.app.core.permissions import Permission
from backend.app.models.bug_report import BugReport
from backend.app.models.user import User
from backend.app.schemas.bug_report import (
    BugReportEnvironment,
    BugReportListItem,
    BugReportListResponse,
    BugReportRequest,
    BugReportResponse,
    Contact,
    ContainerFacts,
    OsFacts,
    PackRetryResponse,
    StartLoggingResponse,
    StopLoggingResponse,
)
from backend.app.services.bug_report import load_survey, save_survey, submit_report, sync_report_statuses
from backend.app.services.bug_report_pack import pack_uploader, retry_available
from backend.app.services.discovery import detect_container_runtime, is_running_in_docker
from backend.app.services.printer_manager import printer_manager
from backend.app.services.support_projection import project_for_issue

router = APIRouter(prefix="/bug-report", tags=["bug-report"])
logger = logging.getLogger(__name__)

# «My reports» polls every 5 s while a pack is in flight, and every relay status
# call asks GitHub once per open issue. Issue states change on a human scale, so
# the relay is asked at most once a minute; in between the last answer stands.
_STATUS_SYNC_INTERVAL_S = 60.0
_status_sync: dict = {"at": None, "result": False}


def _reset_status_sync() -> None:
    _status_sync.update(at=None, result=False)


async def _sync_statuses_throttled(db: AsyncSession) -> bool:
    now = time.monotonic()
    at = _status_sync["at"]
    if at is not None and now - at < _STATUS_SYNC_INTERVAL_S:
        return _status_sync["result"]
    _status_sync["at"] = now
    _status_sync["result"] = await sync_report_statuses(db)
    return _status_sync["result"]


@router.get("/environment", response_model=BugReportEnvironment)
async def get_environment(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
):
    """What this install detects about itself, and the survey its operator answered last time.

    The report form shows the detected facts beside the questions they cannot answer.
    """
    runtime = detect_container_runtime()
    return BugReportEnvironment(
        database_mode=database_mode(),
        container=ContainerFacts(in_container=is_running_in_docker() or bool(runtime), runtime=runtime),
        os=OsFacts(platform=platform.system(), release=platform.release(), architecture=platform.machine()),
        survey=await load_survey(db),
    )


@router.get("/reports", response_model=BugReportListResponse)
async def list_bug_reports(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
):
    """This install's submitted reports, statuses refreshed through the relay."""
    synced = await _sync_statuses_throttled(db)
    # A pack key past its expiry is good for nothing: it is dropped rather than kept.
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    await db.execute(
        update(BugReport)
        .where(BugReport.pack_token_expires_at.is_not(None), BugReport.pack_token_expires_at <= now)
        .values(pack_token=None, pack_upload_url=None, pack_token_expires_at=None)
    )
    await db.commit()
    rows = (await db.execute(select(BugReport).order_by(BugReport.id.desc()).limit(50))).scalars().all()
    return BugReportListResponse(
        synced=synced,
        reports=[
            BugReportListItem(
                id=r.id,
                # the list is a status board, not the report itself — the full
                # text already lives in the GitHub issue the row links to
                description=(r.description[:200] + "…") if len(r.description) > 200 else r.description,
                status=r.status,
                github_issue_number=r.github_issue_number,
                github_issue_url=r.github_issue_url,
                created_at=r.created_at,
                pack_status=r.pack_status,
                pack_error=r.pack_error,
                pack_bytes=r.pack_bytes,
                pack_retry_available=retry_available(r, now),
            )
            for r in rows
        ],
    )


@router.post("/start-logging", response_model=StartLoggingResponse)
async def start_logging(
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    """Enable debug logging and request a fresh status push from every connected printer."""
    async with async_session() as db:
        was_debug, _ = await _get_debug_setting(db)

    if not was_debug:
        async with async_session() as db:
            await _set_debug_setting(db, True)
        _apply_log_level(True)
        logger.info("Bug report: enabled debug logging")

    for printer_id in list(printer_manager._clients.keys()):
        try:
            printer_manager.request_status_update(printer_id)
        except Exception:
            logger.debug("Failed to push_all for printer %s", printer_id)

    return StartLoggingResponse(started=True, was_debug=was_debug)


@router.post("/stop-logging", response_model=StopLoggingResponse)
async def stop_logging(
    was_debug: bool = Query(default=False),
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    """Collect sanitized recent logs and restore the previous log level."""
    try:
        logs = await _get_recent_sanitized_logs()
    except Exception:
        # A report can be submitted without logs. Never return the raw tail or
        # exception text when collection/sanitization is unavailable.
        logs = "Recent logs are unavailable. You can still submit this report."
        logger.warning("Bug report: recent sanitized logs unavailable")
    finally:
        if not was_debug:
            try:
                async with async_session() as db:
                    await _set_debug_setting(db, False)
            finally:
                # Even a failed persistence write must not leave runtime DEBUG on.
                # Its failure still propagates: we cannot claim durable restoration.
                _apply_log_level(False)
            logger.info("Bug report: restored normal logging")

    return StopLoggingResponse(logs=logs)


@router.post("/submit", response_model=BugReportResponse)
async def submit_bug_report(
    report: BugReportRequest,
    request: Request = None,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Submit a bug report via the configured relay; with ``include_pack`` the support pack follows in the background."""
    from backend.app.api.routes.support import _print_state_access

    allowed, scope = await _print_state_access(request, creds)

    if report.environment_survey is not None:
        # Kept with the install so the next report starts filled in; a failed save never costs the report.
        try:
            await save_survey(db, report.environment_survey)
            await db.commit()
        except Exception:
            await db.rollback()
            logger.warning("Bug report: environment survey not saved", exc_info=True)

    support_info = None
    if report.include_support_info:
        try:
            support_info = await _collect_support_info(print_state_scope=scope, include_print_state=allowed)
            if report.debug_logs:
                support_info["recent_logs"] = report.debug_logs
            # ⚠️ Only this path is budgeted. The relay prints the whole payload
            # into a GitHub issue body, which caps at 65 536 characters, and
            # exceeding it is a 422 that loses the entire report — shown to the
            # reporter as "Failed to create GitHub issue", which reads as the
            # relay being down. Two sections scale per printer, so a farm of
            # 13-19 printers already crossed that line.
            #
            # The downloaded ZIP takes the whole payload; it has no limit and is
            # where the maintainer goes for whatever did not fit here.
            support_info, trimmed = project_for_issue(support_info)
            if trimmed:
                support_info["_budget_notes"] = trimmed
                logger.info("Bug report pack trimmed to fit the issue budget: %s", "; ".join(trimmed))
        except Exception:
            logger.exception("Failed to collect support info for bug report")

    result = await submit_report(
        description=report.description,
        contacts=[contact.model_dump() for contact in _contacts(report)],
        environment_survey=report.environment_survey.model_dump(exclude_none=True)
        if report.environment_survey
        else None,
        pack_requested=report.include_pack,
        screenshot_base64=report.screenshot_base64,
        support_info=support_info,
    )
    if result.get("pack_status") == "pending":
        pack_uploader.enqueue(result["report_id"], print_state_allowed=allowed, print_state_scope=scope)
    return BugReportResponse(**result)


def _contacts(report: BugReportRequest) -> list[Contact]:
    """The report's contacts; an older draft's lone ``email`` becomes one when none were given."""
    if report.contacts or not report.email or not report.email.strip():
        return list(report.contacts)
    try:
        return [Contact(channel="email", value=report.email)]
    except ValidationError:
        # Whatever the old field held still reaches the maintainers, just not as an address.
        return [Contact(channel="other", value=report.email.strip()[:200])]


@router.post("/reports/{report_id}/pack/retry", response_model=PackRetryResponse)
async def retry_pack_upload(
    report_id: int,
    request: Request = None,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Build and send a report's support pack again, while its key is still valid."""
    from backend.app.api.routes.support import _print_state_access

    report = (await db.execute(select(BugReport).where(BugReport.id == report_id))).scalar_one_or_none()
    if report is None or not retry_available(report):
        raise HTTPException(
            409, {"error": "pack_retry_unavailable", "message": "This support pack cannot be sent again."}
        )
    report.pack_status = "pending"
    report.pack_error = None
    await db.commit()
    allowed, scope = await _print_state_access(request, creds)
    pack_uploader.enqueue(report_id, print_state_allowed=allowed, print_state_scope=scope)
    return PackRetryResponse(pack_status="pending")
