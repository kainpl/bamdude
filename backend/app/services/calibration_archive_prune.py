"""A calibration print's 3MF goes once its filament is charged and its session is over.

The row of a calibration print is the run's identity, not an archive entry
(``archive_listing``); nobody reprints from it, and the wizard never reads its 3MF.
The 3MF is needed only until the print's filament is charged — the usage tracker
reads it at the end. So it is pruned when two durable facts hold
(vault ``60-specs/calibration-print-not-an-archive-entry-spec`` r4, consilium N1 / R3-1):

- the **usage is closed** — :data:`USAGE_CLOSED` in the row's ``extra_data``, written by
  the accounting side (:func:`usage_closed`): the live completion after Spoolman and the
  partial report, and the restart reconciliation after its booking;
- the **session is terminal** — ``saved`` / ``failed`` / ``cancelled`` / ``printed``
  (``awaiting_user_input`` is not: the wizard waits), set through the one setter in
  ``calibration_service``, which calls :func:`session_ended`.

Each side commits its own fact, then reads the other's: whichever comes second prunes,
and pruning twice does nothing. A row made terminal by a writer that charges nothing
(an operator close, a checkpoint) never gets the usage fact — its 3MF stays, an accepted
leftover. ``no_3mf_available`` is NOT set (the 3MF-recovery invariant sets it only after
a failed download); the row's terminal status is what keeps it out of the download
recovery, which looks only at ``printing`` rows.

The file goes the reference-counted way the archive delete uses: ``file_path`` is
cleared and committed under the file's reference scope — entered under the archive's
guard and its row ``FOR UPDATE``, last of the prune's locks — the references are counted
again in a fresh scope holding no database lock (the post-commit check's shape), and
only an unreferenced file is removed — confined to the
archive root, with its ``.md5`` sidecars; the folder only when empty. The row stays.
"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import func, select

from backend.app.core import database
from backend.app.core.config import settings
from backend.app.models.archive import PrintArchive
from backend.app.services import archive_listing

logger = logging.getLogger(__name__)

USAGE_CLOSED = "usage_closed"
TERMINAL_SESSION_STATES = frozenset({"saved", "failed", "cancelled", "printed"})


async def usage_closed(archive_id: int | None) -> None:
    """The accounting side: the row's filament is charged. Commit the fact, then try to prune."""
    if archive_id is None:
        return
    from backend.app.services.archive_write_scope import archive_write_scope

    async with database.async_session() as db, archive_write_scope(db, archive_id):
        archive = await db.get(PrintArchive, archive_id, populate_existing=True)
        if archive is None or archive_listing.is_listed(archive):
            return
        extra = dict(archive.extra_data or {})
        if not extra.get(USAGE_CLOSED):
            extra[USAGE_CLOSED] = True
            archive.extra_data = extra
        await db.commit()
    await _prune_if_due(archive_id)


async def session_ended(session_id: int) -> None:
    """The session side: the session's terminal state is committed. Try to prune its row's 3MF."""
    async with database.async_session() as db:
        archive_ids = (
            await db.scalars(select(PrintArchive.id).where(PrintArchive.calibration_session_id == session_id))
        ).all()
    for archive_id in archive_ids:
        await _prune_if_due(archive_id)


async def _prune_if_due(archive_id: int) -> bool:
    """Prune when both facts hold and the row is over. True when this call cleared the row's 3MF."""
    from backend.app.models.calibration_session import CalibrationSession
    from backend.app.services.archive_write_scope import (
        archive_file_reference_scope,
        archive_write_scope,
        locked_print,
    )

    async with database.async_session() as db, archive_write_scope(db, archive_id):
        # The row is held before the file-path lock (A26 / L0(d)): a taker of that lock takes every row
        # lock first, as the attach does, and writes under it only what it already holds.
        archive = await locked_print(
            db,
            archive_id,
            select(PrintArchive)
            .where(PrintArchive.id == archive_id)
            .with_for_update()
            .execution_options(populate_existing=True),
        )
        if (
            archive is None
            or archive_listing.is_listed(archive)
            or not archive.file_path
            or archive.status == "printing"
            or not (archive.extra_data or {}).get(USAGE_CLOSED)
            or archive.calibration_session_id is None
        ):
            return False
        session_state = await db.scalar(
            select(CalibrationSession.status).where(CalibrationSession.id == archive.calibration_session_id)
        )
        if session_state not in TERMINAL_SESSION_STATES:
            return False
        stored = archive.file_path
        async with archive_file_reference_scope(db, stored):
            archive.file_path = ""
            archive.extra_data = {**(archive.extra_data or {}), "no_3mf_reason": "calibration_pruned"}
            await db.commit()
    await _remove_if_unreferenced(stored)
    logger.info("Calibration archive %s: 3MF pruned after its filament was charged", archive_id)
    return True


async def _remove_if_unreferenced(stored: str) -> None:
    """Second phase, in a fresh scope: remove the file only when no row references it any more."""
    from backend.app.services.archive_write_scope import archive_file_reference_scope

    async with database.async_session() as check, archive_file_reference_scope(check, stored):
        still = await check.scalar(select(func.count(PrintArchive.id)).where(PrintArchive.file_path == stored))
        if still:
            return
        path = settings.base_dir / stored  # SEC-PATH-OK: confined to the archive root below.
        try:
            relative = path.resolve().relative_to(settings.archive_dir.resolve())
        except (ValueError, OSError):
            logger.error("SECURITY: refusing to prune a 3MF outside the archive root: %s", stored)
            return
        if len(relative.parts) < 2:
            logger.error("SECURITY: refusing a shallow 3MF prune: %s", stored)
            return
        _unlink_with_sidecars(path)


def _unlink_with_sidecars(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
        for sidecar in path.parent.glob(f"{path.name}*.md5"):
            sidecar.unlink(missing_ok=True)
        if path.parent.exists() and not any(path.parent.iterdir()):
            path.parent.rmdir()
    except OSError as exc:
        logger.warning("Calibration 3MF %s not removed: %s", path, exc)
