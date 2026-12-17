"""Auto-queue layer above per-printer print_queue.

Items in this table are *pre-dispatch*: they describe the print's
requirements (target_model, location, filament types) without being
bound to a specific printer. The AutoQueueScheduler periodically scans
pending rows, finds an eligible idle printer, and *copies* the item
into that printer's print_queue. The auto row is then marked
``status='assigned'`` with a back-reference to the per-printer item.

Why a separate table (vs nullable queue_id on print_queue):
- Existing per-printer dispatch flow stays untouched (no nullable FK
  surprises in 20+ code paths that read ``item.queue.printer_id``).
- Routing fields (target_model, required_filament_types,
  filament_overrides, force_color_match) only matter pre-dispatch —
  they don't need to live on every print_queue row.
- Clean conceptual separation: this is a *router*, the print_queue
  is the *executor*.

See ``temp/auto-queue-adaptation-variants.md`` §12 for the full design.
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import JSON, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, false, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.core.database import Base

if TYPE_CHECKING:
    from backend.app.models.printer_location import PrinterLocation


class AutoQueueItem(Base):
    """Pre-dispatch queue item — auto-distributed to any eligible printer."""

    __tablename__ = "auto_queue_items"
    # The order figures and the order's queue section read an order's
    # undistributed rows (spec workshop-order-queue); measured plan in m191.
    __table_args__ = (
        CheckConstraint("failed_return_count >= 0", name="ck_aq_return_count"),
        CheckConstraint("unsent_return_count >= 0", name="ck_aq_unsent_return_count"),
        Index("ix_auto_queue_items_project_status", "project_id", "status"),
        Index("ix_auto_queue_items_swap_declaration_identity", "swap_declaration_identity", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Immutable for the row's life, new for every row (m217): the AutoQueue job's name in a job's lineage, since the
    # numeric id is reused on SQLite. A transfer back into the AutoQueue re-arms the same row and keeps it.
    recovery_identity: Mapped[str | None] = mapped_column(
        String(36), default=lambda: str(uuid.uuid4()), unique=True, index=True
    )
    # Immutable order choices copied at creation. Promotion/rebalance picks the
    # sliced model's entry; NULL retains the existing operator-profile path.
    order_print_options: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # What the slicer explicitly chose for a Virtual Printer job (m243), under the queue row's option
    # names. Laid over the composed profile at assignment; NULL for every job not sent by a slicer.
    slicer_options: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Only the guarded failed-return publication advances these. A manual
    # never-started transfer keeps this logical job's count and dispatch proof.
    failed_return_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failed_return_proof: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    unsent_return_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    unsent_return_proof: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Source file (mirrors print_queue: archive_id XOR library_file_id)
    #
    # ⚠️ SET NULL, not CASCADE (m173) — same reasoning as the per-printer row:
    # purging an archive used to delete the router row that named it, which is
    # exactly the "my source went away" case the queue source exists to survive
    # (queue-source-spool spec §4, §10). SQLite enforces no FK rule; the detach
    # there is code, beside the delete paths.
    archive_id: Mapped[int | None] = mapped_column(ForeignKey("print_archives.id", ondelete="SET NULL"), nullable=True)
    library_file_id: Mapped[int | None] = mapped_column(
        ForeignKey("library_files.id", ondelete="SET NULL"), nullable=True
    )

    # The immutable local copy of the bytes this row's work prints (m173) and the
    # versioned per-job metadata about it. An assigned row keeps its reference
    # until the shared cleanup releases it, so the promoted per-printer item and
    # its router half hold the blob together (spec §7, §9). See
    # ``models/print_queue.py`` for the full note on both columns.
    queue_source_id: Mapped[int | None] = mapped_column(
        ForeignKey("queue_sources.id", ondelete="RESTRICT"), nullable=True, index=True
    )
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

    # Routing target (upstream-style)
    # target_model: normalized printer model code, e.g. "X1C", "P1S", "K1C", "A1MINI"
    target_model: Mapped[str | None] = mapped_column(String(50), nullable=True)
    target_location_id: Mapped[int | None] = mapped_column(
        ForeignKey("printer_locations.id", ondelete="RESTRICT"), nullable=True
    )
    target_location: Mapped["PrinterLocation | None"] = relationship(lazy="selectin")
    # JSON array of required filament types extracted from 3MF, user-overridable
    # Example: '["PLA","PETG"]'
    required_filament_types: Mapped[str | None] = mapped_column(Text, nullable=True)
    # JSON array of filament overrides, same format as upstream:
    # [{"slot_id":1,"type":"PLA","color":"#FF0000","force_color_match":true}, ...]
    filament_overrides: Mapped[str | None] = mapped_column(Text, nullable=True)
    feed_policy: Mapped[str] = mapped_column(String(20), default="auto", server_default="auto", nullable=False)
    force_color_match: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    allow_base_material_match: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1", nullable=False)

    # Multi-plate: one plate = one row (plate_id is 1-indexed)
    plate_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Legacy submission values.  The scheduler resolves the originating
    # operator's per-model profile when it promotes this model-agnostic row;
    # these columns remain for API compatibility with older writers.
    bed_levelling: Mapped[bool] = mapped_column(Boolean, default=True)
    flow_cali: Mapped[bool] = mapped_column(Boolean, default=True)
    layer_inspect: Mapped[bool] = mapped_column(Boolean, default=False)
    timelapse: Mapped[bool] = mapped_column(Boolean, default=False)
    # Retained for legacy clients.  A target-model profile supplies the value
    # used by ``PrintQueueItem.timelapse_storage`` at promotion.
    timelapse_storage: Mapped[str | None] = mapped_column(String(20), nullable=True)
    use_ams: Mapped[bool] = mapped_column(Boolean, default=True)
    mesh_mode_fast_check: Mapped[bool] = mapped_column(Boolean, default=True)
    # Per-VP auto-print G-code injection opt-in (#1516). Copied from the source
    # VP onto this router row, then onto the per-printer print_queue item at
    # promotion. Default off; no-op unless snippets exist for the target model.
    gcode_injection: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    execute_swap_macros: Mapped[bool] = mapped_column(Boolean, default=True)
    swap_macro_events: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Retained for legacy clients.  The profile's deselected event macros are
    # resolved against the target model at promotion.
    selected_macro_ids: Mapped[str | None] = mapped_column(Text, nullable=True)

    # The slicer's per-filament physical-nozzle array (#1780), captured by a
    # VP in auto_queue mode and promoted verbatim onto the per-printer item —
    # see ``PrintQueueItem.nozzle_mapping`` for the full story. m156.
    nozzle_mapping: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Scheduling
    position: Mapped[int] = mapped_column(Integer, default=0)
    scheduled_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    manual_start: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_off_after: Mapped[bool] = mapped_column(Boolean, default=False)
    require_previous_success: Mapped[bool] = mapped_column(Boolean, default=False)

    # Lifecycle
    # status: pending | assigned | cancelled | failed (unavailable source; manual retry)
    #
    # ``cancelled`` only ever appears on a row that was already routed, whose
    # per-printer item outlives the cancel so the operator can retry it.
    # Cancelling a row that never reached a printer deletes it instead: nothing
    # links to such a row and nothing reads it back, so parked as ``cancelled``
    # it was invisible and permanent at once.
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    waiting_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    assigned_to_item_id: Mapped[int | None] = mapped_column(
        ForeignKey("print_queue.id", ondelete="SET NULL"), nullable=True
    )
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # SJF + been_jumped (sticky starvation guard, never reset)
    print_time_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    been_jumped: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Batch grouping — UUID v4 shared across N copies; mirrors print_queue.batch_id
    batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)

    # The person's own label (m309, upstream #3847); the printer job it becomes takes it.
    label: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # Stamped by ``services/queue_rebalance.py`` when the auto-queue moved this
    # row's work to another printer model (m171): ``rebalanced_from_model`` is
    # the model it targeted before, in the display spelling (``P1S``), and
    # ``rebalanced_at`` the moment. The panel's badge and the scheduler's
    # per-line cooldown read them. NULL = nobody moved it.
    rebalanced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rebalanced_from_model: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Tracking
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    # «Remove from the library once it has started printing» (m315, N07): the printer row's own column, carried
    # to the row this one is promoted to (``PrintQueueItem.cleanup_library_identity``).
    cleanup_library_identity: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Relationships
    archive: Mapped["PrintArchive | None"] = relationship()
    library_file: Mapped["LibraryFile | None"] = relationship()
    project: Mapped["Project | None"] = relationship()
    created_by: Mapped["User | None"] = relationship()
    assigned_to: Mapped["PrintQueueItem | None"] = relationship(foreign_keys=[assigned_to_item_id])
    # See ``models/print_queue.py`` — read-only navigation for the synchronous
    # response builder, which must describe the row from the bytes it owns.
    queue_source: Mapped["QueueSource | None"] = relationship(viewonly=True)


from backend.app.models.archive import PrintArchive  # noqa: E402
from backend.app.models.library import LibraryFile  # noqa: E402
from backend.app.models.print_queue import PrintQueueItem  # noqa: E402
from backend.app.models.project import Project  # noqa: E402
from backend.app.models.queue_source import QueueSource  # noqa: E402
from backend.app.models.user import User  # noqa: E402

# Canonical declarations also carry migration-owned indexes into portable DDL.
Index("ix_auto_queue_batch_id", AutoQueueItem.batch_id)
Index("ix_auto_queue_status_position", AutoQueueItem.status, AutoQueueItem.position)
