"""Durable copy of the filament-attribution context for an in-flight print."""

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base


class ActivePrintSession(Base):
    """Print-start context the completion path needs, persisted per printer.

    ``usage_tracker._active_sessions`` holds the same data in memory, and the
    tray-change log lives on ``PrinterState``. Both die with the process, so a
    restart mid-print silently destroys filament attribution: without the
    assignment snapshot a spool unlinked at runout can't be resolved, and
    without the tray-change log an AMS-backup switch charges the whole print to
    whichever tray happened to finish it — the spool that actually ran dry is
    charged nothing.

    One row per printer — a printer runs one print at a time. Written at print
    start, appended to on every tray change, deleted at completion. A leaked row
    (a completion we never saw) is harmless: print start overwrites it, and the
    restore path refuses a row that does not belong to the print the printer is
    running — by its ``archive_identity`` when stamped, else by ``print_name``.

    ⚠️ **No ``plate_id`` here, unlike upstream.** Our plate authority is
    ``PrintArchive.plate_index``, which is already in the database — the
    completion path reads it there and so survives a restart by construction.
    Copying it into a second row would be a second source of truth for the same
    question.

    The Spoolman writer has had an equivalent durable row since #1820
    (``active_print_spoolman``); this is the internal-inventory counterpart.

    ``Base.metadata.create_all()`` creates a missing table on normal startup.
    AS-IS imports replace that schema; m221 freezes the missing-table shape
    before adding its owner columns. Other missing-table startups work like
    ``active_print_spoolman``, whose first migration (m101) added a column to a
    table create_all had already made.
    """

    __tablename__ = "active_print_sessions"

    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"), primary_key=True)

    print_name: Mapped[str] = mapped_column(default="")
    started_at: Mapped[datetime] = mapped_column(DateTime)

    # tray_now at print start — reliable, unlike at completion where the printer
    # has usually retracted and reports 255.
    tray_now_at_start: Mapped[int] = mapped_column(default=-1)

    # Slicer slot -> global tray, as dispatched: [2]. The live MQTT ``mapping``
    # field is not a substitute — AMS backup rewrites it to the substitute tray.
    ams_mapping: Mapped[list | None] = mapped_column(JSON, nullable=True)

    # {"<ams_id>-<tray_id>": spool_id} — the assignment map as it stood before
    # the print could disturb it.
    spool_assignments: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # {"<ams_id>-<tray_id>": remain%} for the remain-delta fallback path.
    tray_remain_start: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # [[global_tray_id, layer_num], ...] mirroring PrinterState.tray_change_log.
    tray_change_log: Mapped[list | None] = mapped_column(JSON, nullable=True)

    # The ``recovery_identity`` of the archive this session's start bound (m221): the execution it belongs
    # to, whatever name the printer reports later (GH #115). Stamped by ``usage_tracker.claim_session`` once
    # the start's archive is decided, or at creation by an adoption. See ``usage_tracker.session_belongs_to``.
    archive_identity: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # True on every row an owner-aware start wrote (m221). With no ``archive_identity`` such a row is a start
    # no archive has claimed -- proof of nothing, never lent. NULL marks a row an earlier version wrote: only
    # those keep the exact-name rule (Codex USO-3).
    owner_tracked: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    # What stood in each tray when the print started (m308, G03 §H8): presence, declared type, colour and
    # preset, and feed path per tray, with ``start_seen`` -- ``usage_attribution.start_tray_snapshot``.
    # Written once by ``usage_tracker.on_print_start`` for both inventory writers; NULL on a row written
    # before it, which proves no feed path.
    tray_snapshot_start: Mapped[dict | None] = mapped_column(JSON, nullable=True)
