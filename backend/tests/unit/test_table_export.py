"""The table export toolkit: a CSV / XLSX written to a scratch file, and the grant's canonical query.

Exports (the archive's, the spools') write their rows into a file under
``DATA_DIR/table-exports/`` while the request still holds its session, then
hand the finished file out; the browser saves it itself, by a one-time link
bound to the export's parameters (``canonical_query``).
"""

import asyncio
import csv
from datetime import timezone
from decimal import Decimal
from io import StringIO
from zoneinfo import ZoneInfo

import pytest

from backend.app.api.routes._table_export_grant import canonical_query
from backend.app.core import timezones
from backend.app.core.timezones import zone_named
from backend.app.services import table_export
from backend.app.services.table_export import TableExportOptions, TableWriter, file_response


@pytest.fixture(autouse=True)
def _scratch(monkeypatch, tmp_path):
    monkeypatch.setattr(table_export.settings, "base_dir", tmp_path)
    return tmp_path


def test_csv_writer_guards_text_and_formats_decimals():
    options = TableExportOptions(delimiter="semicolon", decimal="comma", encoding="utf-8-bom")
    writer = TableWriter(options, ["a", "b", "c", "d", "e"], sheet_title="T")
    writer.write(["=1+1", 1.5, 3, None, "Котушка"])
    writer.write(["x", Decimal("2.25"), 0, "", "y"])
    path = writer.finish()

    raw = path.read_bytes()
    assert raw.startswith("\ufeff".encode())
    rows = list(csv.reader(StringIO(raw.decode("utf-8-sig")), delimiter=";"))
    assert rows[0] == ["a", "b", "c", "d", "e"]
    assert rows[1] == ["'=1+1", "1,5", "3", "", "Котушка"]
    assert rows[2] == ["x", "2,25", "0", "", "y"]


def test_csv_writer_verbatim_leaves_text():
    writer = TableWriter(TableExportOptions(), ["a"], sheet_title="T", text="verbatim")
    writer.write(["'x"])
    writer.write(["=1+1"])
    rows = list(csv.reader(StringIO(writer.finish().read_text(encoding="utf-8"))))
    assert rows == [["a"], ["'x"], ["=1+1"]]


def test_csv_tab_delimiter_and_plain_utf8():
    writer = TableWriter(TableExportOptions(delimiter="tab"), ["a", "b"], sheet_title="T")
    writer.write([1.5, "z"])
    raw = writer.finish().read_bytes()
    assert not raw.startswith("\ufeff".encode())
    assert raw.decode("utf-8").splitlines() == ["a\tb", "1.5\tz"]


def test_xlsx_writer_types():
    from openpyxl import load_workbook

    writer = TableWriter(TableExportOptions(format="xlsx"), ["Name", "Grams"], sheet_title="Archives")
    writer.write(["=1+1", 12.5])
    writer.write([None, 3])
    path = writer.finish()

    assert path.suffix == ".xlsx"
    sheet = load_workbook(path).active
    assert sheet.title == "Archives"
    assert sheet["A1"].value == "Name"
    assert sheet["A1"].font.bold
    assert sheet["A2"].value == "=1+1"
    assert sheet["A2"].data_type == "s"
    assert sheet["B2"].value == 12.5
    assert sheet["B3"].value == 3
    assert sheet.freeze_panes == "A2"


def test_a_file_lives_in_the_scratch_folder(_scratch):
    path = TableWriter(TableExportOptions(), ["a"], sheet_title="T").finish()
    assert path.parent == _scratch / table_export.SCRATCH_DIRNAME


async def test_discard_and_response_remove_the_file():
    writer = TableWriter(TableExportOptions(), ["a"], sheet_title="T")
    writer.write(["x"])
    writer.discard()
    assert list(table_export.scratch_root().iterdir()) == []

    path = TableWriter(TableExportOptions(format="xlsx"), ["a"], sheet_title="T").finish()
    response = file_response(path, "out.xlsx", "xlsx")
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert response.headers["cache-control"] == "no-store"
    assert "out.xlsx" in response.headers["content-disposition"]

    async def receive():
        await asyncio.Event().wait()

    async def gone(message):
        if message["type"] == "http.response.body":
            raise OSError("the client went away")

    scope = {"type": "http", "method": "GET", "headers": []}
    with pytest.raises(OSError, match="went away"):
        await response(scope, receive, gone)
    assert not path.exists()


def test_clean_scratch_removes_what_an_earlier_run_left():
    TableWriter(TableExportOptions(), ["a"], sheet_title="T").finish()
    TableWriter(TableExportOptions(), ["a"], sheet_title="T").finish()
    assert table_export.clean_scratch() == 2
    assert list(table_export.scratch_root().iterdir()) == []
    assert table_export.clean_scratch() == 0


def test_canonical_query_is_order_free():
    assert canonical_query({"b": "1", "a": ["y", "x"], "c": None, "d": False, "e": True, "f": "", "g": []}) == (
        "a=x&a=y&b=1&e=true"
    )
    assert canonical_query({"n": 3, "s": "a b"}) == "n=3&s=a+b"


def test_zone_named(monkeypatch):
    monkeypatch.setattr(timezones, "server_timezone", lambda: timezone.utc)
    assert zone_named("Europe/Kyiv") == ZoneInfo("Europe/Kyiv")
    assert zone_named("Nowhere/X") is timezone.utc
    assert zone_named(None) is timezone.utc
    assert zone_named("  ") is timezone.utc
