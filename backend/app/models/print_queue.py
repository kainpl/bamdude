import uuid
from datetime import datetime
from uuid import uuid4

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, false, func
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from backend.app.core.database import Base


class PrintQueueItem(Base):
    """Print queue item - always assigned to a specific printer's queue."""

    __tablename__ = "print_queue"
    # The order figures and the order's queue section read an order's pending
    # rows (spec workshop-order-queue); measured plan in m191.
    __table_args__ = (
        Index("ix_print_queue_project_status", "project_id", "status"),
        Index("ix_print_queue_archive", "archive_id"),
        Index("ix_print_queue_swap_declaration_identity", "swap_declaration_identity", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    recovery_identity: Mapped[str | None] = mapped_column(
        String(36), default=lambda: str(uuid4()), unique=True, index=True
    )
    # Separate from the physical failure code. The receipt is historical proof,
    # not a cascading FK to an AutoQueue row that an operator may later replace.
    returned_receipt_identity: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # Written by AutoQueue promotion. An unset value provides no proof for an unsent return.
    placement_basis: Mapped[str | None] = mapped_column(String(72), nullable=True)

    # Queue assignment (required - every item belongs to a printer's queue)
    queue_id: Mapped[int] = mapped_column(ForeignKey("printer_queues.id"), nullable=False)

    # Waiting reason - why this pending item hasn't started yet
    # e.g. "Plate not cleared", "Printer offline", "Drying in progress", "Previous print failed"
    waiting_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    waiting_reason_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    waiting_reason_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @validates("waiting_reason", "status", "scheduled_time", "manual_start", "queue_id", "position")
    def _invalidate_wait_reason(self, key, value):
        # A recorded decision must not survive retry/reorder/edit or a legacy
        # producer replacing its prose. The scheduler sets the typed decision
        # AFTER setting waiting_reason. Loading from the DB skips validators.
        if key == "status":
            # Every assignment of ``status`` voids the deferral proof (G03 B, A16 / R11), whatever the old and new
            # values: ``printing -> pending -> printing`` before one flush must not leave a stale token. Only
            # ``defer_claim``'s own Core compare-and-set writes it.
            self.deferred_claim_token = None
        if getattr(self, key, None) != value:
            if key != "waiting_reason" and key in self.__dict__:
                self.waiting_reason = None
            self.waiting_reason_code = None
            self.waiting_reason_checked_at = None
        return value

    # Source file (either archive_id OR library_file_id; archive created at print start from library file)
    #
    # ⚠️ SET NULL, not CASCADE (m173). This was the one cascade that destroyed a
    # job because its *source* went away: purging an archive took every queue row
    # naming it, on PostgreSQL, silently. A job with a queue source of its own no
    # longer depends on the archive, so the navigational link nulls and the work
    # survives (queue-source-spool spec §4, §10). SQLite enforces no FK rule at
    # all, so the detach there is code, beside the delete paths. ``archive_id``
    # also doubles as the *execution* archive of a running print, which is a
    # second reason nothing may cascade off it.
    archive_id: Mapped[int | None] = mapped_column(ForeignKey("print_archives.id", ondelete="SET NULL"), nullable=True)
    # SET NULL on library file delete so queue items survive as "orphan" rows
    # with their archive_id (if any) still pointing at a valid archive. The
    # delete_file endpoint explicitly nulls this too for SQLite installs where
    # PRAGMA foreign_keys is off by default.
    library_file_id: Mapped[int | None] = mapped_column(
        ForeignKey("library_files.id", ondelete="SET NULL"), nullable=True
    )

    # The immutable local copy of the bytes this job prints (m173). NULL is a
    # legacy row — one queued before the spool existed, or an exempt one
    # (external / calibration). RESTRICT: a blob a job still names may not be
    # deleted out from under it, and nulling the reference instead would turn a
    # runnable job into one with no source at all. See ``models/queue_source.py``
    # and spec §4.
    queue_source_id: Mapped[int | None] = mapped_column(
        ForeignKey("queue_sources.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    # Versioned per-job metadata about that source: ``provenance`` (the original
    # kind/id, for navigation and audit only), the display filename, the format
    # and the archive plate fallback. Deliberately NOT a second home for the
    # job's own ``project_id`` / ``project_line_id`` / ``created_by_id`` — those
    # stay canonical as columns (spec §4). The blob is shared; this is not.
    auto_eject: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    auto_eject_settings: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    source_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # This job's incarnation for the swap-declaration refresh's compare-and-set (swap-source-declaration spec
    # r3 §3): a new one for every new row -- a clone, a promotion, a reused integer id -- kept across updates.
    swap_declaration_identity: Mapped[str | None] = mapped_column(
        String(36), nullable=True, default=lambda: str(uuid.uuid4())
    )

    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)
    project_line_id: Mapped[int | None] = mapped_column(
        ForeignKey("project_lines.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # Scheduling
    position: Mapped[int] = mapped_column(Integer, default=0)
    scheduled_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # None = ASAP
    manual_start: Mapped[bool] = mapped_column(Boolean, default=False)

    # Power management
    auto_off_after: Mapped[bool] = mapped_column(Boolean, default=False)

    # Gate: refuse to dispatch when the last finished print on this printer
    # failed or was aborted (m116). Lived only on AutoQueueItem between m002 and
    # m116, where nothing read it — see that migration's docstring.
    require_previous_success: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Set on a *failed* item to drop it out of the gate's lookback, so one
    # failure does not keep skipping everything queued behind it after the
    # operator has dealt with it. Reached through ``unskip``.
    gate_acknowledged: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # «Print anyway» (G02 N12, m312): a person let this job go past a short spool «Loaded filament first»
    # held it for. Written only by its door (``POST /queue/{id}/print-anyway``).
    skip_filament_check: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")

    # Who put this row here (m160). Since 0.5.4 EVERY print holds a queue row
    # while it runs — a direct print claims one at dispatch, an external one
    # gets one made at print start — so "there is a queue row" stopped meaning
    # "somebody queued this", and the queue-completed notifications began
    # firing after prints nobody scheduled.
    #
    # ⚠️ It is a property of the ROW, not of the run. ``answer_by_repeating``
    # re-arms the same row rather than copying it, so a repeat keeps the origin
    # it was born with — a repeated external print stays external and still
    # raises no queue event, while a repeated queue item still counts. That is
    # the intended reading of "repeat": do again exactly what was done.
    origin: Mapped[str] = mapped_column(String(16), default="queue", server_default="queue", nullable=False)

    # AMS mapping: JSON array of global tray IDs per filament slot
    # Format: "[5, -1, 2, -1]" - position=slot_id-1, value=global tray ID, -1=unused
    filament_routing: Mapped[str | None] = mapped_column(Text, nullable=True)
    ams_mapping: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Plate ID for multi-plate 3MF files (1-indexed, None = plate 1)
    plate_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Print options
    bed_levelling: Mapped[bool] = mapped_column(Boolean, default=True)
    flow_cali: Mapped[bool] = mapped_column(Boolean, default=True)
    layer_inspect: Mapped[bool] = mapped_column(Boolean, default=False)
    timelapse: Mapped[bool] = mapped_column(Boolean, default=False)
    # Which medium records it — 'internal' / 'external', NULL = whatever the
    # machine defaults to. Only meaningful with ``timelapse`` on and only on
    # machines that have internal storage; re-checked against the card at
    # dispatch, because the card can leave between queueing and printing.
    timelapse_storage: Mapped[str | None] = mapped_column(String(20), nullable=True)
    use_ams: Mapped[bool] = mapped_column(Boolean, default=True)
    # Nozzle offset calibration before print — dual-nozzle printers only
    # (H2D/H2D Pro/H2C/X2D). Encoded as 1 (run) / 2 (skip) in the project_file
    # MQTT payload; forced to 2 on single-nozzle machines regardless (#1682).
    nozzle_offset_cali: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # Tri-state calibration-mode overlay (off / auto / on) — SAFE spec
    # 2026-07-22. NULLABLE with NO default on purpose: NULL means "derive from
    # the legacy bool companion above" so every existing row is behaviour-
    # identical without a backfill. The bool columns stay the source of truth
    # for off/on; these carry only the extra 'auto' state (or mirror the bool).
    # Readers: mode = <x>_mode or ('on' if <x> else 'off'). Added to existing
    # DBs by migration m106; a boot self-check asserts they exist.
    bed_levelling_mode: Mapped[str | None] = mapped_column(String(8), nullable=True)
    flow_cali_mode: Mapped[str | None] = mapped_column(String(8), nullable=True)
    nozzle_offset_cali_mode: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # Quick Vibration Check. False: the dispatch comments the M970 commands out of
    # the uploaded copy (``services/gcode_patcher.py``, which also says why "mesh").
    mesh_mode_fast_check: Mapped[bool] = mapped_column(Boolean, default=True)
    # Swap-mode macro execution intent. Paired with ``swap_macro_events`` (JSON
    # array of event keys, e.g. ["swap_mode_start","swap_mode_change_table"])
    # so the operator can disable individual events while keeping the feature
    # on. Only honoured for printers that have swap mode enabled; on non-swap
    # printers the API route stores ``execute_swap_macros=False`` regardless
    # of what the client sent. Dispatch-side logic TBD.
    execute_swap_macros: Mapped[bool] = mapped_column(Boolean, default=True)
    swap_macro_events: Mapped[str | None] = mapped_column(Text, nullable=True)

    # JSON array of ``macros.id`` the operator ticked for this job. Non-swap
    # macros are opt-in per print: NULL and ``[]`` both mean "run none", and
    # every path without a dialog leaves it NULL.
    selected_macro_ids: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Auto-Print G-code Injection (#422). When True, dispatch resolves the
    # ``gcode_snippets`` setting (per-model JSON: ``{model: {start_gcode,
    # end_gcode}}``), substitutes ``{header_keys}`` from the 3MF gcode header,
    # and splices the snippets into the plate gcode at
    # ``; MACHINE_START_GCODE_END`` (start) / ``; EXECUTABLE_BLOCK_END`` (end) before FTP upload.
    # Anchored after the printer's own startup block — slicer-side
    # custom-start-gcode semantics, not "before homing/bed-mesh".
    gcode_injection: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")

    # Preheat / heat-soak override (#1468). 'inherit' uses the global preheat_enabled
    # setting; 'on' / 'off' force the per-item decision. The chamber target falls
    # through: per-item override → max(filament-map[loaded tray type]) → 0 (skips the
    # chamber phase). Default 'inherit' so existing queue items behave exactly as before
    # the migration. See services/preheat.py + services/background_dispatch.py.
    preheat_override: Mapped[str] = mapped_column(String(20), default="inherit", server_default="inherit")
    preheat_chamber_target_override: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # H2C dual-nozzle-rack slicer pick preservation (#1780). BambuStudio's
    # project_file MQTT command for rack-swap-capable models (O1C2 today)
    # carries the slicer's per-filament physical nozzle position IDs — a
    # ``list[int]`` straight off the wire — in ``nozzle_mapping``. Stored here
    # as an opaque JSON string, forwarded verbatim through the dispatch chain
    # and replayed into ``command["print"]["nozzle_mapping"]`` (dual-nozzle
    # only) so the firmware honours the user's pick instead of falling back to
    # "last matching nozzle type" auto-pick. NULL on every other model.
    #
    # DISTINCT from ``utils/threemf_tools.extract_nozzle_mapping_from_3mf``,
    # which returns a server-derived slot→physical-extruder ``dict[int, int]``
    # that feeds per-filament ``nozzle_id`` and never reaches
    # command["print"]. Keep the two strictly separate.
    nozzle_mapping: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Which rack position each filament GROUP prints from on an H2C (upstream
    # #1784), as the operator picked it: JSON ``{group_id: 1-based position}``.
    # The 3MF states the pick nowhere. Kept as the pick rather than expanded into
    # ``nozzle_mapping`` above, whose meaning is "BambuStudio decided, forward
    # verbatim"; ``background_dispatch`` re-checks it against the live rack and
    # refuses the print when it no longer fits. NULL = assign them at dispatch.
    # m187.
    nozzle_rack_choice: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Status: pending, printing, completed, failed, skipped, cancelled
    status: Mapped[str] = mapped_column(String(20), default="pending")

    # Batch grouping - UUID string shared by all items created together via quantity>1.
    # Nullable: single-copy adds (quantity=1) leave this unset.
    batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)

    # The person's own label, such as an order number (m309, upstream #3847): every copy of the job keeps
    # it, and the print it starts takes it as its note (job_lineage.stamp_execution).
    label: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # Tracking
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # The deferral proof (m253): the start token of the attempt a no-effect deferral sent back to pending,
    # written only by that deferral and voided by the next claim and by every other status write. A Stop that
    # waited for the lane acts on a pending row only when this names the attempt it read (G03 B, A16).
    deferred_claim_token: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The closed class of a failed row: a ``utils/failure_reasons`` key, decided
    # from the typed result where the attempt ended — never parsed out of
    # ``error_message``, which is its human detail. NULL on rows from before m208
    # and on every row that is not failed. Added to existing DBs by m208.
    error_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Dispatch attempts this row has spent. Taken in the same commit as the
    # scheduler's final claim, so a crash mid-dispatch has spent it too; a
    # typed refusal before anything was published gives its own one back, and
    # an operator's Retry opens a new budget. Capped at DISPATCH_MAX_ATTEMPTS
    # (print_scheduler) so a wedged printer isn't retried forever (#2555).
    # Added to existing DBs by migration m108.
    dispatch_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    # User tracking
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    # «Remove from the library once it has started printing» (m315, N07): the library file's incarnation its
    # author agreed to remove (``LibraryIdentity`` fields, captured when the row was queued), never a flag or a
    # path. The dispatch removes that file once the printer accepted the print, if it is still that file and the
    # author still may delete it; the print itself reads its own copy (``queue_sources``). Moves with the job
    # (promotion, transfer to AutoQueue); a copy (Clone, Retry) starts without it.
    cleanup_library_identity: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # The recovery_identity of the AutoQueue row this row was promoted from (m217), written only by the promotion:
    # the lineage a slicer connector follows, where the numeric id below may name a different row after a reuse.
    source_auto_identity: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)

    # Auto-queue traceability — set when this item was created by AutoQueueScheduler
    # via assignment from auto_queue_items. NULL for items added directly to a
    # specific printer's queue (the existing flow).
    source_auto_item_id: Mapped[int | None] = mapped_column(
        ForeignKey("auto_queue_items.id", ondelete="SET NULL"), nullable=True
    )

    # Filament Calibration tagging (m062). When True, the dispatcher routes
    # the on_print_complete hook to flip the linked calibration_session row
    # to awaiting_user_input (or saved, for tower modes) instead of treating
    # it as a normal print.
    is_calibration: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    calibration_session_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Relationships
    queue: Mapped["PrinterQueue"] = relationship(back_populates="items")
    archive: Mapped["PrintArchive | None"] = relationship()
    library_file: Mapped["LibraryFile | None"] = relationship()
    project: Mapped["Project | None"] = relationship(back_populates="queue_items")
    created_by: Mapped["User | None"] = relationship()
    # Read-only navigation to the blob, for the SYNCHRONOUS response builders: they
    # have to describe the job from the bytes it owns, and they cannot await
    # (``filament_intake.loaded_descriptor``). No ``back_populates`` on purpose —
    # the blob is shared by every job that names it and must never be able to
    # cascade anything onto them; who owns it is a query the GC runs (§9).
    queue_source: Mapped["QueueSource | None"] = relationship(viewonly=True)

    # Convenience property to get printer_id via queue
    @property
    def printer_id(self) -> int | None:
        """Get printer_id from the queue relationship."""
        return self.queue.printer_id if self.queue else None


from backend.app.models.archive import PrintArchive  # noqa: E402
from backend.app.models.library import LibraryFile  # noqa: E402
from backend.app.models.printer_queue import PrinterQueue  # noqa: E402
from backend.app.models.project import Project  # noqa: E402
from backend.app.models.queue_source import QueueSource  # noqa: E402
from backend.app.models.user import User  # noqa: E402
