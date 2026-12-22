from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base


class PrinterFileRecord(Base):
    """One file of ours on a printer's storage: where it lies and whether its bytes are still ours (m319).

    Two things in one row. The *obligation*: a file we put on the printer and must take away again
    (``path``, ``moving_to``, ``state``). The *proof*: a baseline taken once, from the listing right
    after our own upload, that later listings must match (``proof_*``). A proof can be void while the
    obligation stays: the file is then still cleared, never reused. ``archive_id`` is provenance with
    no foreign key, pinned by ``archive_identity`` (the archive's ``recovery_identity``) because an
    archive id can be issued again. ``services/printer_file_reuse.py`` is the table's ONE writer
    (spec reprint-from-printer-storage §2, §10).
    """

    __tablename__ = "printer_file_records"
    __table_args__ = (
        UniqueConstraint("printer_id", "storage", "path", name="uq_printer_file_records_path"),
        Index("ix_printer_file_records_printer", "printer_id"),
        # A move compares-and-sets by row id; a reissued id would match the next file's row.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id"), nullable=False)
    # "external" (the card, FTP) or "internal" (the printer's own storage, the tunnel).
    storage: Mapped[str] = mapped_column(String(16), nullable=False)
    path: Mapped[str] = mapped_column(String(512), nullable=False)
    # Where the file is being moved; committed before the RENAME, cleared after it.
    moving_to: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # staged / started / ended / parked (services/printer_file_reuse).
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    archive_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    archive_identity: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    proof_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The printer's naive wall clock, as the listing reports it.
    proof_mtime: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    proof_mtime_quality: Mapped[str | None] = mapped_column(String(16), nullable=True)
    proof_void: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    superseded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    person_closed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    # Naive UTC.
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
