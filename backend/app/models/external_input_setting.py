"""A person's name and link for one external spool input of a printer (upstream #3874).

An external input is often more than a bare spool holder: a dryer, a feeder or a buffer with
its own web page. A row gives one input of one printer a display name, shown in place of
"External" / Ext-L / Ext-R / Ext-n, and an optional http(s) link the slot's menu opens in a
new tab.

Keyed by the printer and the input's stored index ``(255, ext_index)`` (``utils/tray_ids``):
0 / 1 on single and dual-nozzle printers (254 / 255), 2..8 on a direct rack's further inputs.
Never by the global tray id – a tray number is computed in one place.

The row dies with its printer: the printer delete removes it explicitly
(``PRINTER_CASCADE_MODELS``), as every printer-owned table. Created by ``create_all`` on a
fresh install and by m307 on an existing one; both name the constraint and index the same.
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base


class ExternalInputSetting(Base):
    __tablename__ = "external_input_settings"
    __table_args__ = (UniqueConstraint("printer_id", "ext_index", name="uq_external_input_setting"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"), nullable=False, index=True)
    # The input's stored index (255, 0..8) – utils/tray_ids.external_slot_index.
    ext_index: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    link: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )
