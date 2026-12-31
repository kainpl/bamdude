"""Per-part state of one printed plate (m158).

Seeded wherever an archive gains its 3MF (dispatch, attach, adoption,
backfill); the live counterpart of the flat ``PrintArchive.defective_count``.
``identify_ids`` is the M623 id space the firmware skips by — the skip
callback intersects against it without reopening any file.
"""

from sqlalchemy import JSON, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base


class PrintArchivePart(Base):
    __tablename__ = "print_archive_parts"

    id: Mapped[int] = mapped_column(primary_key=True)
    archive_id: Mapped[int] = mapped_column(ForeignKey("print_archives.id", ondelete="CASCADE"), index=True)
    # Canonical name, original spelling (display); name_key is the
    # lowercased aggregation key — see services/part_names.py.
    name: Mapped[str] = mapped_column(String(512))
    name_key: Mapped[str] = mapped_column(String(512), index=True)
    identify_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    defective: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Pieces an order, or a line of it, received or gave to free stock before it was deleted (m335):
    # they are counted elsewhere, and this print hands them to nobody again. Written only by
    # ``print_pieces`` and carried over by ``archive_parts.seed_archive_parts``.
    used: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Pieces the order the print is in received of it or gave to free stock, written down as it does
    # (m338) – the order's own books name a line and a part, never a print. The same two write it.
    taken: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # The products of that order the print's plate belonged to when it did (m340): the file may be taken out of
    # them later, and the pieces are theirs all the same. NULL – nothing was taken. The same two write it.
    taken_for: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)

    @property
    def handed_over(self) -> int:
        """What a finished print hands over: what came out good, less what was used of it, and never less than
        its order took: a piece found bad after that was handed over good, and is written off where it went."""
        good = (self.quantity or 0) - (self.defective or 0) - (self.used or 0)
        return max(0, good, self.taken or 0)

    @property
    def defective_used(self) -> int:
        """Of ``defective``, the pieces that had been used: what is left of the print does not cover them."""
        return max(0, (self.defective or 0) + (self.used or 0) + (self.taken or 0) - (self.quantity or 0))
