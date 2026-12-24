"""On-demand 3MF download retry for archives that have no file yet.

``on_print_start`` creates the archive row when the print starts and only
then goes looking for the 3MF, so a row with ``file_path=""`` means one of
two things: the download is still running, or it failed (FTP hiccup, path
mismatch, slow SD, transient disconnect) and left
``extra_data["no_3mf_available"]``.  Both look identical to a query, which
is why the handler holds :meth:`claim` for the length of its own download.

This service offers three one-shot retry triggers — there is intentionally
**no** background periodic loop, because many prints are shorter than any
reasonable periodic cycle:

1. **Startup sweep** — on BamDude startup, try every ``status='printing'``
   fallback archive once (useful after a backend restart).
2. **On printer connect** — when a printer reconnects, try its
   ``status='printing'`` fallback archives once.
3. **Manual** — ``POST /archives/{id}/retry-download`` calls
   :meth:`retry_archive` to attempt a single download for that archive.

A person can also give the file themselves (``POST /archives/{id}/print-file``,
:meth:`attach_given_file`): the same claim and the same attach, without a printer.

The final attempt before SD cleanup (``on_print_complete``) is inlined
in ``main.py`` directly (the last-chance block), since it needs to run
between archive-id resolution and SD-file deletion.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from sqlalchemy import or_, select

from backend.app.core.config import settings
from backend.app.core.database import async_session
from backend.app.core.websocket import ws_manager
from backend.app.models.archive import PrintArchive
from backend.app.models.printer import Printer
from backend.app.services.archive import ArchiveService
from backend.app.services.archive_download import last_download_failure_reason, try_download_3mf

logger = logging.getLogger(__name__)

# Result status of a retry attempt:
#   recovered         — 3MF downloaded + attached to the archive row
#   already_has_file  — archive already populated, nothing to do
#   in_progress       — another retry for this archive is currently running
#   failed            — download failed (FTP unreachable / file not on SD)
#   error             — unexpected error (archive / printer not found, etc.)
RetryStatus = Literal["recovered", "already_has_file", "in_progress", "failed", "error"]


class ArchiveDownloadRetryService:
    """On-demand 3MF download retries — no background loop."""

    def __init__(self):
        # Per-archive in-progress guard.  Lives across the lifetime of
        # one retry call (FTP download + attach).  Any concurrent caller
        # (startup sweep, connect hook, last-chance, manual API) sees
        # the lock taken and skips immediately instead of starting a
        # duplicate FTP session.
        self._in_progress: set[int] = set()
        self._lock = asyncio.Lock()

    def in_progress(self, archive_id: int) -> bool:
        """Read-only: a download or attach for this archive is running now."""
        return archive_id in self._in_progress

    @asynccontextmanager
    async def claim(self, archive_id: int) -> AsyncIterator[bool]:
        """Hold the in-progress guard for a download this service isn't running.

        ``on_print_start`` creates the archive row before it fetches the 3MF,
        so for the whole length of that fetch the row is indistinguishable
        from one waiting to be filled: ``status='printing'``, empty
        ``file_path``. That is exactly what both automatic triggers select on,
        and a printer reconnect mid-download is not an edge case — the
        dispatcher causes reconnects itself.

        Without this claim the reconnect hook opens a second FTP session for a
        file already coming down, and it cannot notice: it reads ``file_path``
        *before* its own download, so the early-return has long since passed
        by the time the handler attaches. It would then attach on top, cutting
        a second archive directory and orphaning the first on disk.

        Deliberately in-memory. A crash mid-download leaves nothing behind,
        which is the correct state — the startup sweep should pick that row up.

        ⚠️ Yields whether the claim is THIS caller's (G10 A7). A caller that got
        ``False`` must not download or attach — another download of the same
        archive is already on its way, and a second would attach on top of it.
        """
        async with self._lock:
            mine = archive_id not in self._in_progress
            if mine:
                self._in_progress.add(archive_id)
        try:
            yield mine
        finally:
            # Only release what we took: releasing on behalf of whoever really
            # holds it would reopen the very window this guard closes.
            if mine:
                async with self._lock:
                    self._in_progress.discard(archive_id)

    async def start(self):
        """Startup sweep: retry every ``status='printing'`` fallback archive once.

        Called from ``main.py::lifespan`` after dispatch worker is up.
        Safe to call even when nothing needs retrying.
        """
        async with async_session() as db:
            result = await db.execute(
                select(PrintArchive.id)
                .where(or_(PrintArchive.file_path == "", PrintArchive.file_path.is_(None)))
                .where(PrintArchive.status == "printing")
            )
            archive_ids = [row[0] for row in result.all()]

        if not archive_ids:
            return

        logger.info(
            "Archive download retry: startup sweep — %d printing fallback archive(s) to try",
            len(archive_ids),
        )
        for archive_id in archive_ids:
            await self.retry_archive(archive_id)  # status ignored — logged inside

    async def retry_printer_archives(self, printer_id: int) -> int:
        """Retry every ``status='printing'`` fallback archive for *printer_id*.

        Returns the number of archives that successfully got their 3MF.
        Called from the printer-connect hook.
        """
        async with async_session() as db:
            result = await db.execute(
                select(PrintArchive.id)
                .where(PrintArchive.printer_id == printer_id)
                .where(or_(PrintArchive.file_path == "", PrintArchive.file_path.is_(None)))
                .where(PrintArchive.status == "printing")
            )
            archive_ids = [row[0] for row in result.all()]

        if not archive_ids:
            return 0

        recovered = 0
        for archive_id in archive_ids:
            if await self.retry_archive(archive_id) == "recovered":
                recovered += 1
        return recovered

    async def retry_archive(self, archive_id: int) -> RetryStatus:
        """Attempt a single 3MF download for one archive.

        Returns one of ``RetryStatus``.  Safe to call concurrently — a
        second caller while one is in flight gets ``"in_progress"``
        immediately (no queuing, no duplicate FTP sessions).
        """
        async with self._lock:
            if archive_id in self._in_progress:
                logger.info(
                    "retry_archive: archive %s already has a retry in progress — skipping",
                    archive_id,
                )
                return "in_progress"
            self._in_progress.add(archive_id)

        try:
            return await self._do_retry(archive_id)
        finally:
            async with self._lock:
                self._in_progress.discard(archive_id)

    async def attach_given_file(self, archive_id: int, path: Path, filename: str) -> RetryStatus:
        """Complete an archive that has no 3MF with one a person gave (upstream #4024).

        The caller has checked that the file is this print's and removes ``path`` afterwards. A name a person
        gave proves nothing about the printer's card, so it finishes no pending swap declaration.
        """
        async with self.claim(archive_id) as claimed:
            if not claimed:
                return "in_progress"
            async with async_session() as db:
                archive = await db.get(PrintArchive, archive_id)
                if archive is None:
                    return "error"
                if archive.file_path:
                    return "already_has_file"
                facts = (archive.printer_id, archive.plate_index, archive.recovery_identity)
            attached = await self._attach(archive_id, *facts, path, filename, given_by_person=True)
            return "recovered" if attached else "failed"

    async def _attach(
        self,
        archive_id: int,
        printer_id: int | None,
        plate_index: int | None,
        archive_identity: str | None,
        path: Path,
        filename: str,
        *,
        received_name: str | None = None,
        given_by_person: bool = False,
    ) -> bool:
        """Attach ``path`` to the archive and hand what it says to everything that waited for it."""
        attached_path: str | None = None
        async with async_session() as db:
            ok = await ArchiveService(db).attach_3mf_to_archive(
                archive_id,
                path,
                filename,
                received_name=received_name,
                expected_identity=archive_identity,
                given_by_person=given_by_person,
            )
            if ok and printer_id is not None:
                # Re-fetch with the freshly-attached file_path + push
                # printable_objects into MQTT state. This is the missing
                # bridge that lets the skip-objects modal work for prints
                # started directly from the printer (chicken-and-egg —
                # the modal's gate condition needs printable_objects_count
                # > 0, but until this hook runs, that count stays 0 and
                # the frontend never asks for objects).
                refreshed = (
                    await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
                ).scalar_one_or_none()
                if refreshed is not None and refreshed.recovery_identity == archive_identity:
                    from backend.app.services.archive import load_objects_from_archive_into_state
                    from backend.app.services.layer_projection import notify_current_print_source_ready
                    from backend.app.services.printer_manager import printer_manager

                    # Only of a print that still runs: the state is the printer's current print, and the
                    # objects of an earlier one would be offered for skipping on another's plate.
                    if refreshed.status in ("printing", "paused"):
                        load_objects_from_archive_into_state(refreshed, printer_id)
                    notify_current_print_source_ready(printer_manager, printer_id, refreshed)
                    attached_path = refreshed.file_path
        if not ok:
            return False
        if attached_path:
            # Spoolman's tracking row was written at print start, without this file: hand it the
            # figures now, or the print is charged by the remain% change alone. Never fatal.
            try:
                from backend.app.services.printer_manager import printer_manager as _printer_manager
                from backend.app.services.spoolman_tracking import attach_recovered_3mf

                async with async_session() as tracking_db:
                    await attach_recovered_3mf(
                        printer_id,
                        archive_id,
                        attached_path,
                        tracking_db,
                        _printer_manager,
                        plate_id=plate_index,
                        archive_identity=archive_identity,
                    )
            except Exception as e:  # noqa: BLE001 -- the file is attached; accounting falls back as before
                logger.warning("Archive %s: Spoolman tracking not updated for its late 3MF: %s", archive_id, e)
        await ws_manager.send_archive_updated({"id": archive_id, "recovered_3mf": True})
        return True

    async def _do_retry(self, archive_id: int) -> RetryStatus:
        """Inner retry logic — callers should hold the per-archive guard."""
        async with async_session() as db:
            archive = (await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))).scalar_one_or_none()
            if archive is None:
                logger.warning("retry_archive: archive %s not found", archive_id)
                return "error"
            if archive.file_path:
                # Already has a file — nothing to do.
                return "already_has_file"
            if archive.printer_id is None:
                logger.warning("retry_archive: archive %s has no printer_id", archive_id)
                return "error"

            printer = (await db.execute(select(Printer).where(Printer.id == archive.printer_id))).scalar_one_or_none()
            if printer is None:
                logger.warning("retry_archive: printer for archive %s not found", archive_id)
                return "error"

            meta = archive.extra_data or {}
            print_data = meta.get("_print_data") or {}
            subtask_name = print_data.get("subtask_name") or meta.get("original_subtask")
            filename = print_data.get("filename") or archive.filename
            plate_index = archive.plate_index
            archive_identity = archive.recovery_identity

        logger.info(
            "Archive retry: archive %s (printer %s, subtask=%s)",
            archive_id,
            printer.name,
            subtask_name,
        )

        temp_dir: Path = settings.archive_dir / "temp"
        download_result = await try_download_3mf(printer, subtask_name, filename, temp_dir)
        if not download_result:
            logger.info("Archive retry: archive %s — download failed", archive_id)
            async with async_session() as marker_db:
                await ArchiveService(marker_db).mark_3mf_unavailable(
                    archive_id, reason=last_download_failure_reason(printer.id), expected_identity=archive_identity
                )
            return "failed"

        temp_path, downloaded_filename = download_result
        try:
            # Never another plate's file (upstream a4cfbd42 part 3). The print-
            # start guard (#1204) refuses a 3MF that holds another plate than the
            # one running and leaves the row empty — and every trigger here comes
            # back with the same stale name that fetched it. Checked in the one
            # place all four triggers pass through; a later retry that finds the
            # running plate's file still attaches it. An unknown plate on either
            # side is no contradiction.
            if plate_index is not None:
                from backend.app.services.archive import sliced_plate_indices_in_3mf

                plates = sliced_plate_indices_in_3mf(temp_path)
                if plates and plate_index not in plates:
                    logger.warning(
                        "Archive retry: archive %s — %s holds plate(s) %s, not the printed plate %s; not attaching",
                        archive_id,
                        downloaded_filename,
                        sorted(plates),
                        plate_index,
                    )
                    async with async_session() as marker_db:
                        await ArchiveService(marker_db).mark_3mf_unavailable(
                            archive_id, expected_identity=archive_identity
                        )
                    return "failed"

            if await self._attach(
                archive_id,
                archive.printer_id,
                plate_index,
                archive_identity,
                temp_path,
                downloaded_filename,
                received_name=downloaded_filename,
            ):
                logger.info("Archive retry: recovered 3MF for archive %s", archive_id)
                return "recovered"
            else:
                logger.warning("Archive retry: attach failed for archive %s", archive_id)
                async with async_session() as marker_db:
                    await ArchiveService(marker_db).mark_3mf_unavailable(archive_id, expected_identity=archive_identity)
                return "failed"
        finally:
            try:
                if temp_path.exists():
                    temp_path.unlink()
            except OSError:
                pass


archive_download_retry = ArchiveDownloadRetryService()
