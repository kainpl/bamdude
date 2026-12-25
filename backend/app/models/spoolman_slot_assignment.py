"""Spoolman spool ↔ AMS slot binding.

When BamDude is configured against a Spoolman backend, this is the source of
truth for which Spoolman spool occupies a given (printer, ams, tray) slot.
Spoolman's own ``spool.location`` field is left untouched — operators may
populate it manually for human-readable storage information.

Mirrors :class:`SpoolAssignment` (local-DB inventory) — both tables coexist;
the inventory route picks one based on ``settings.inventory_backend``.
"""

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String, UniqueConstraint, false, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.core.database import Base


class SpoolmanSlotAssignment(Base):
    __tablename__ = "spoolman_slot_assignments"

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"))
    ams_id: Mapped[int] = mapped_column(Integer)
    tray_id: Mapped[int] = mapped_column(Integer)
    spoolman_spool_id: Mapped[int] = mapped_column(Integer)
    # Spoolman's own ``registered`` stamp of the spool the writer proved: with the
    # number it names ONE spool (m266, ``services/spoolman_spool_identity``). NULL is a
    # row from before m266, stamped by the first confirming reader.
    spool_registered: Mapped[str | None] = mapped_column(String(40), nullable=True)
    assigned_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # Nothing reached the printer when the spool was assigned (it was offline): the slot
    # is configured on its first AMS report with the slot loaded (upstream #3771, m303).
    # Kept only while the row names the same spool -- number and stamp; every writer
    # that puts another spool here writes it false (``spoolman_slot_ledger.UPSERT_SLOT``).
    pending_config: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # The reel the row was made for: the tags its slot read then, comma-separated, or ''
    # for a reel without one (upstream #4005, m328, ``services/spoolman_slot_tags``). NULL --
    # not known: a row from before m328, or one made while the printer was away.
    tray_tag: Mapped[str | None] = mapped_column(String(64), nullable=True)

    printer: Mapped["Printer"] = relationship()  # noqa: F821

    __table_args__ = (
        UniqueConstraint("printer_id", "ams_id", "tray_id", name="uq_spoolman_slot_assignment"),
        # 0-7: standard AMS units. 32 / 33: a direct rack's AMS 3H / AMS 3P
        # (H3C / P3C, m272). 128-191: AMS-HT (H2C / H2D — each AMS-HT unit
        # uses its own ams_id in that range, single tray per unit). 255:
        # external / virtual tray. Widened in m074 to fix upstream Bambuddy
        # #1274 — AMS-HT slot links were dying with
        # ``CHECK constraint failed: ck_spoolman_slot_ams_id_range``.
        CheckConstraint(
            "(ams_id >= 0 AND ams_id <= 7) OR ams_id IN (32, 33) OR (ams_id >= 128 AND ams_id <= 191) OR ams_id = 255",
            name="ck_spoolman_slot_ams_id_range",
        ),
        # Trays 0-3; a rack AMS and a direct rack's external inputs (stored as
        # (255, 0..8), utils/tray_ids) up to 8 — the widest rack. A P3C's
        # seven is checked in code (TrayLayout.accepts_slot), m272.
        CheckConstraint(
            "tray_id >= 0 AND (tray_id <= 3 OR (ams_id IN (32, 33, 255) AND tray_id <= 8))",
            name="ck_spoolman_slot_tray_id_range",
        ),
    )


from backend.app.models.printer import Printer  # noqa: E402, F401
