"""A library file's previous version (spec library-file-new-version r3, §1, §7).

One row per file at most: a new version supersedes the previous one through the content-delete plan (the row in
the transaction, the bytes after the commit). ``relative_path`` names the previous bytes relative to the data
dir — the old UUID file of a managed row, or the managed copy taken before a share file was replaced — and is
``None`` when only the metadata survives (a share file rewritten behind BamDude's back, seen by the scan).

``plate_pairs`` maps the previous version's plate index to the current one's (string keys, JSON), so a job still
printing the previous bytes is counted against the product plate its plate became (``plan_engine.recipes_for_job``).

The foreign key has no ``ON DELETE`` rule on purpose: a file's deletion removes this row through
``content_delete_rows``, never through the database (inv-content-deletion-owns-plan-and-commit).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base

VERSION_ORIGINS: tuple[str, ...] = ("upload", "makerworld", "scan", "revert")


class LibraryFileVersion(Base):
    __tablename__ = "library_file_versions"
    __table_args__ = (
        # m281 names the one-row-per-file rule; a fresh schema carries the same constraint, not an unnamed index.
        UniqueConstraint("library_file_id", name="uq_library_file_versions_library_file_id"),
        CheckConstraint("origin IN ('upload', 'makerworld', 'scan', 'revert')", name="ck_library_file_versions_origin"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    library_file_id: Mapped[int] = mapped_column(Integer, ForeignKey("library_files.id"), nullable=False)
    file_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, nullable=False)
    file_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    relative_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    file_metadata: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    plate_pairs: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
