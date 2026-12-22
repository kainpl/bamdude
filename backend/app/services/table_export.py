"""A table export (the archive's, the spools') written to a scratch file, then handed out.

One mechanism for every list export:

* the rows are read and written **inside the request**, while its session is
  open, into ``DATA_DIR/table-exports/<uuid>.<csv|xlsx>`` — never a whole file
  held in memory, and no database session in the response body (the request's
  transaction ends before its response, ``get_db``);
* the finished file goes out whole as a ``WholeFileResponse`` whose lease
  deletes it once it is sent or the client went away; a start clears what an
  earlier run left (``clean_scratch``);
* the browser saves it itself, by a one-time link bound to the export's
  parameters (``api/routes/_table_export_grant.py``) — it never reads the
  download into a Blob.

CSV takes the same locale knobs everywhere: a European spreadsheet wants ``;``
cells and ``,`` decimals, and Windows Excel needs the BOM to read UTF-8.
"""

from __future__ import annotations

import csv
import logging
import uuid
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from fastapi.responses import FileResponse
from pydantic import BaseModel

from backend.app.core.config import settings
from backend.app.services.live_media import WholeFileResponse
from backend.app.utils.http import build_content_disposition
from backend.app.utils.spreadsheet import csv_literal

logger = logging.getLogger(__name__)

SCRATCH_DIRNAME = "table-exports"

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_CSV_MEDIA_TYPE = "text/csv; charset=utf-8"
_DELIMITERS = {"comma": ",", "semicolon": ";", "tab": "\t"}
_XLSX_COLUMN_WIDTH = 18


class TableExportOptions(BaseModel):
    """The file's format and, for CSV, its locale."""

    format: Literal["csv", "xlsx"] = "csv"
    delimiter: Literal["comma", "semicolon", "tab"] = "comma"
    decimal: Literal["dot", "comma"] = "dot"
    encoding: Literal["utf-8", "utf-8-bom"] = "utf-8"


def scratch_root() -> Path:
    return Path(settings.base_dir) / SCRATCH_DIRNAME  # SEC-PATH-OK: a module constant under DATA_DIR


def clean_scratch() -> int:
    """Remove every file an earlier run left in the scratch folder; returns how many went."""
    root = scratch_root()
    if not root.is_dir():
        return 0
    removed = 0
    for entry in root.iterdir():
        if entry.is_file() and not entry.is_symlink():
            entry.unlink(missing_ok=True)
            removed += 1
    return removed


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove export scratch file %s", path.name, exc_info=True)


class TableWriter:
    """Rows into one scratch file, CSV or XLSX.

    ``text="guard"`` prefixes a text cell a spreadsheet would read as a formula
    (``csv_literal``); ``"verbatim"`` writes cells as given, for a caller that
    escapes its own text (the spool CSV, whose import reads its escapes back).
    XLSX cells are never formulas: every string is written as a string.
    """

    def __init__(
        self,
        options: TableExportOptions,
        headers: list[str],
        *,
        sheet_title: str,
        text: Literal["guard", "verbatim"] = "guard",
    ) -> None:
        self._options = options
        self._guard = text == "guard"
        root = scratch_root()
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / f"{uuid.uuid4().hex}.{options.format}"
        self._handle = None
        self._csv = None
        self._book = None
        self._sheet = None
        try:
            if options.format == "xlsx":
                self._open_xlsx(headers, sheet_title)
            else:
                self._open_csv(headers)
        except BaseException:
            self.discard()
            raise

    def _open_csv(self, headers: list[str]) -> None:
        encoding = "utf-8-sig" if self._options.encoding == "utf-8-bom" else "utf-8"
        self._handle = self.path.open("w", encoding=encoding, newline="")
        self._csv = csv.writer(self._handle, delimiter=_DELIMITERS[self._options.delimiter])
        self._csv.writerow(headers)

    def _open_xlsx(self, headers: list[str], sheet_title: str) -> None:
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell
        from openpyxl.styles import Font
        from openpyxl.utils import get_column_letter

        self._book = Workbook(write_only=True)
        self._sheet = self._book.create_sheet(sheet_title)
        self._sheet.freeze_panes = "A2"
        for index in range(1, len(headers) + 1):
            self._sheet.column_dimensions[get_column_letter(index)].width = _XLSX_COLUMN_WIDTH
        bold = Font(bold=True)
        header_cells = []
        for title in headers:
            cell = WriteOnlyCell(self._sheet, value=title)
            cell.font = bold
            header_cells.append(cell)
        self._sheet.append(header_cells)

    def _csv_cell(self, value: Any) -> Any:
        if value is None:
            return ""
        if isinstance(value, bool):
            return value
        if isinstance(value, (float, Decimal)):
            text = str(value)
            return text.replace(".", ",") if self._options.decimal == "comma" else text
        if isinstance(value, str) and self._guard:
            return csv_literal(value)
        return value

    def _xlsx_cell(self, value: Any) -> Any:
        from openpyxl.cell import WriteOnlyCell

        if isinstance(value, Decimal):
            value = float(value)
        cell = WriteOnlyCell(self._sheet, value=value)
        if isinstance(value, str):
            # openpyxl otherwise infers formulas and Excel error cells from strings.
            cell.data_type = "s"
        return cell

    def write(self, row: Sequence[Any]) -> None:
        if self._csv is not None:
            self._csv.writerow([self._csv_cell(value) for value in row])
        else:
            self._sheet.append([self._xlsx_cell(value) for value in row])

    def finish(self) -> Path:
        """Close the file and return it; on a failure the file is removed and the error raised."""
        try:
            if self._handle is not None:
                self._handle.close()
                self._handle = None
            elif self._book is not None:
                self._book.save(self.path)
                self._book = None
        except BaseException:
            self.discard()
            raise
        return self.path

    def discard(self) -> None:
        """Abandon the file: close what is open and remove it."""
        if self._handle is not None:
            try:
                self._handle.close()
            except OSError:
                pass
            self._handle = None
        self._book = None
        _remove(self.path)


class _ScratchLease:
    """The one read of a scratch file: over, however the sending ended, the file goes.

    Released once the file is closed, by the header door's own response and by
    the live-media body the one-time link is sent through alike. A background
    task would not do: Starlette runs one only after a response was sent whole,
    and before the live-media body closes the file.
    """

    def __init__(self, path: Path):
        self._path = path

    def start(self) -> bool:
        return True

    def release(self) -> None:
        _remove(self._path)


def file_response(path: Path, filename: str, fmt: str) -> FileResponse:
    """The finished file, removed from the scratch folder once the response is over."""
    return WholeFileResponse(
        path,
        media_type=XLSX_MEDIA_TYPE if fmt == "xlsx" else _CSV_MEDIA_TYPE,
        headers={"Content-Disposition": build_content_disposition(filename), "Cache-Control": "no-store"},
        lease=_ScratchLease(path),
    )
