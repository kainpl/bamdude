"""A spool's link to a filament on 3D Filament Profiles (upstream #2981, m304).

One table for both inventories, as each spool links to at most one 3DFP filament:
``spool_id`` for a built-in spool, ``spoolman_spool_id`` for a Spoolman one. Spoolman
owns its spools but not this link, which is why it lives here rather than in a Spoolman
extra field: those would appear, editable, in Spoolman's own UI and in every other client.

A Spoolman number proves nothing on its own (m266): ``spoolman_registered`` is the
``registered`` stamp of the spool the link was made for, and a reader judges the link by
``spoolman_spool_identity.verdict`` -- a link of another spool under the number is not
shown and goes (``services/threedfp_links``). The rows go with their spool through the
doors that delete it, never by a foreign-key action alone.
"""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base


class ThreeDfpSpoolLink(Base):
    __tablename__ = "threedfp_spool_links"
    __table_args__ = (
        CheckConstraint(
            "(spool_id IS NULL) <> (spoolman_spool_id IS NULL)",
            name="ck_threedfp_spool_links_one_inventory",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    spool_id: Mapped[int | None] = mapped_column(
        ForeignKey("spool.id", ondelete="CASCADE"), unique=True, index=True, nullable=True
    )
    spoolman_spool_id: Mapped[int | None] = mapped_column(Integer, unique=True, index=True, nullable=True)
    spoolman_registered: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # The 3DFP filament id, as 3DFP last returned it: ids change when two filaments are
    # merged there, and the response carries the surviving one.
    filament_id: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())
