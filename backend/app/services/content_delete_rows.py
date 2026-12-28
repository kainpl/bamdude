"""Flush-only deletion seams. Callers own the complete guards, commit and disk cleanup.

These literal child policies also run on SQLite, where FK actions are disabled.
No helper in this module takes a lock, commits, opens a session or touches disk.
So the queue counters a source release made stale are the caller's too: after its
root commit and outside its plan it calls ``queue_source_release.recount_released_queues``.
"""

from dataclasses import dataclass

from sqlalchemy import delete, select, update

from backend.app.models.archive import PrintArchive
from backend.app.models.library import LibraryFile, LibraryFileTag, LibraryFolder
from backend.app.services import (
    library_file_photos,
    part_stock,
    queue_source_release,
    spool_usage_service,
    spoolman_usage_history,
)
from backend.app.services.product_sync import purge_file_product_links


@dataclass(frozen=True)
class ArchiveRemoval:
    id: int
    identity: str
    file_path: str | None


@dataclass(frozen=True)
class LibraryRemoval:
    id: int
    file_path: str | None
    thumbnail_path: str | None
    external: bool
    covers: tuple[str, ...] = ()
    # A STEP file's view mesh in the thumbnails directory: removed after the commit like the picture, for a managed
    # file and an external one alike (spec step-3d-viewer-mesh §7).
    view_mesh_path: str | None = None


@dataclass(frozen=True)
class VersionRemoval:
    """A file's previous-version bytes, removed after the commit once no record names them."""

    library_file_id: int
    relative_path: str


@dataclass(frozen=True)
class FolderRemoval:
    vp_ids: tuple[int, ...]


async def archive_rows(db, archive: PrintArchive) -> ArchiveRemoval:
    from backend.app.models.active_print_spoolman import ActivePrintSpoolman
    from backend.app.models.archive_part import PrintArchivePart
    from backend.app.models.downtime import DowntimeEvent
    from backend.app.models.print_completion_receipt import PrintCompletionReceipt
    from backend.app.models.print_wear_row import PrintWearRow
    from backend.app.models.printer import Printer
    from backend.app.services.print_usage_journal import delete_for_archive

    result = ArchiveRemoval(archive.id, archive.recovery_identity, archive.file_path)
    await queue_source_release.source_purged(
        db, archive_ids=[archive.id], reason=queue_source_release.REASON_ARCHIVE_DELETED
    )
    from backend.app.services import archive_media

    await archive_media.forget_archives(db, [archive.id])
    await spool_usage_service.detach_archives(db, [archive.id])
    await spoolman_usage_history.detach_archive(db, archive.id)
    await part_stock.detach_archive(db, archive.id)
    await delete_for_archive(db, archive.id)
    for model in (PrintArchivePart, PrintCompletionReceipt, ActivePrintSpoolman):
        await db.execute(delete(model).where(model.archive_id == archive.id))
    # A print's wear rows leave with the record but stay as wear (m318): an accessory's counter is
    # its rows, and deleting a print's record does not un-wear it -- as the printer's counters.
    await db.execute(
        update(PrintWearRow)
        .where(PrintWearRow.archive_id == archive.id)
        .values(archive_id=None)
        .execution_options(synchronize_session=False)
    )
    await db.execute(update(LibraryFolder).where(LibraryFolder.archive_id == archive.id).values(archive_id=None))
    # A downtime event keeps the failed print's name; only the link goes (SQLite keeps FK actions off).
    await db.execute(
        update(DowntimeEvent)
        .where(DowntimeEvent.archive_id == archive.id)
        .values(archive_id=None)
        .execution_options(synchronize_session=False)
    )
    # So does a downtime wait (its writer detaches it).
    from backend.app.services import downtime_waits

    await downtime_waits.detach_archive(db, archive.id)
    await db.execute(
        update(Printer)
        .where(Printer.awaiting_plate_clear_archive_id == archive.id)
        .values(awaiting_plate_clear_archive_id=None)
    )
    await db.delete(archive)
    await db.flush()
    return result


async def library_rows(db, file: LibraryFile, *, reason=queue_source_release.REASON_FILE_DELETED) -> LibraryRemoval:
    from backend.app.models.library_file_makerworld_meta import LibraryFileMakerworldMeta
    from backend.app.services.library_trash import forget_file_notes

    metadata = await db.scalar(
        select(LibraryFileMakerworldMeta).where(LibraryFileMakerworldMeta.library_file_id == file.id)
    )
    covers = tuple(path for path in (metadata.cover_path, metadata.variant_cover_path) if path) if metadata else ()
    result = LibraryRemoval(
        file.id,
        file.file_path,
        file.thumbnail_path,
        bool(file.is_external),
        covers,
        view_mesh_path=file.view_mesh_path,
    )
    await db.execute(update(PrintArchive).where(PrintArchive.library_file_id == file.id).values(library_file_id=None))
    await queue_source_release.source_purged(db, library_file_ids=[file.id], reason=reason)
    await purge_file_product_links(db, [file.id])
    await library_file_photos.forget_files(db, [file.id])
    from backend.app.services import drukarmy_files, library_import_meta

    await library_import_meta.forget_files(db, [file.id])
    await drukarmy_files.detach_library_file(db, file.id)
    await forget_file_notes(db, [file.id])
    await db.execute(delete(LibraryFileTag).where(LibraryFileTag.file_id == file.id))
    await db.execute(delete(LibraryFileMakerworldMeta).where(LibraryFileMakerworldMeta.library_file_id == file.id))
    from backend.app.services.library_versions import supersede

    # Its previous version goes with it: the row now, the bytes after the commit.
    await supersede(db, file.id)
    await db.delete(file)
    await db.flush()
    from backend.app.services.library_delete_cleanup import stage

    stage(db, result)
    return result


async def detach_maintenance_history(db, printer_maintenance_ids) -> None:
    """The history of maintenance items about to go stays, without its item (N09).

    Its names were kept at the reset; ``SET NULL`` as the FK says, written here because
    SQLite keeps foreign keys off. Before the caller deletes the items.
    """
    from backend.app.models.maintenance import MaintenanceHistory

    ids = sorted(set(printer_maintenance_ids))
    if ids:
        await db.execute(
            update(MaintenanceHistory)
            .where(MaintenanceHistory.printer_maintenance_id.in_(ids))
            .values(printer_maintenance_id=None)
            .execution_options(synchronize_session=False)
        )


async def forget_printer_in_maintenance_history(db, printer_id: int) -> None:
    """The history of a printer about to go stays, under the name it had (N09).

    A printer number is never handed out again (m262); ``SET NULL`` keeps the FK on
    PostgreSQL and both backends alike. Before the caller deletes the printer.
    """
    from backend.app.models.maintenance import MaintenanceHistory

    await db.execute(
        update(MaintenanceHistory)
        .where(MaintenanceHistory.printer_id == printer_id)
        .values(printer_id=None)
        .execution_options(synchronize_session=False)
    )


async def delete_maintenance_history(db, *conditions) -> int:
    """Delete history rows matching ``conditions`` — the cleanup doors' one delete (N09).

    The items stay as they are (``last_performed_*`` untouched). Returns the rows deleted.
    """
    from backend.app.models.maintenance import MaintenanceHistory

    result = await db.execute(
        delete(MaintenanceHistory).where(*conditions).execution_options(synchronize_session=False)
    )
    return result.rowcount or 0


async def folder_rows(db, folder_ids):
    """Disposable folder links, after its files have all been trashed/detached."""
    from backend.app.models.library_scan import LibraryScanJob
    from backend.app.models.virtual_printer import VirtualPrinter
    from backend.app.services import drukarmy_folders
    from backend.app.services.library_delete_cleanup import stage
    from backend.app.services.product_sync import purge_folder_product_links

    ids = sorted(set(folder_ids))
    if not ids:
        return
    await purge_folder_product_links(db, ids)
    await db.execute(delete(LibraryScanJob).where(LibraryScanJob.folder_id.in_(ids)))
    await drukarmy_folders.detach_folders(db, ids)
    vp_ids = tuple(await db.scalars(select(VirtualPrinter.id).where(VirtualPrinter.target_folder_id.in_(ids))))
    await db.execute(
        update(VirtualPrinter).where(VirtualPrinter.target_folder_id.in_(ids)).values(target_folder_id=None)
    )
    if vp_ids:
        stage(db, FolderRemoval(vp_ids))
