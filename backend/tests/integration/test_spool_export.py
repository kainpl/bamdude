"""The spool export on the one table-export mechanism: CSV or XLSX, by a one-time link.

The CSV is the importer's round-trip format and stays byte for byte what
``spool_csv.serialize`` writes; XLSX carries the same columns with numbers as
numbers. A browser saves either by a one-time link bound to the export's
parameters (``POST /inventory/spools/export/link``).
"""

import csv
from io import BytesIO, StringIO

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from backend.app.models.group import Group
from backend.app.models.spool import Spool
from backend.app.models.user import User
from backend.app.services import spool_csv, table_export
from backend.tests.integration.test_workshop_library_rights import _jwt, _key, _user

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.fixture(autouse=True)
def _scratch(monkeypatch, tmp_path):
    monkeypatch.setattr(table_export.settings, "base_dir", tmp_path)
    return tmp_path / table_export.SCRATCH_DIRNAME


def _bare_client() -> AsyncClient:
    from backend.app.main import app

    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.fixture
async def spools(db_session):
    rows = [
        Spool(material="PLA", brand="Polymaker", color_name="Jade White", rgba="e8e8e8ff", label_weight=1000,
              weight_used=250.5, cost_per_kg=19.99),
        Spool(material="PETG", brand="=HYPERLINK(1)", color_name="Червоний", label_weight=750, weight_used=0),
    ]  # fmt: skip
    db_session.add_all(rows)
    await db_session.commit()
    return rows


async def test_spool_csv_bytes_unchanged(async_client, db_session, spools):
    """The header door's CSV is exactly ``serialize`` — the importer reads it back."""
    response = await async_client.get(
        "/api/v1/inventory/spools/export", params={"delimiter": "semicolon", "decimal": "comma"}
    )
    assert response.status_code == 200, response.text
    from backend.app.services import inventory_service

    filters = await inventory_service.build_spool_filters(db_session, archived="active")
    listed = await inventory_service.list_spools(db_session, filters=filters)
    expected = spool_csv.serialize(list(listed), delimiter="semicolon", decimal="comma")
    assert response.content.replace(b"\r\n", b"\n") == expected.replace(b"\r\n", b"\n")


async def test_spool_xlsx_has_the_csv_columns_and_numbers(async_client, spools):
    from openpyxl import load_workbook

    as_csv = await async_client.get("/api/v1/inventory/spools/export")
    as_xlsx = await async_client.get("/api/v1/inventory/spools/export", params={"format": "xlsx"})
    assert as_xlsx.status_code == 200, as_xlsx.text
    assert as_xlsx.headers["content-type"].startswith(table_export.XLSX_MEDIA_TYPE)

    csv_rows = list(csv.reader(StringIO(as_csv.content.decode("utf-8"))))
    sheet = load_workbook(BytesIO(as_xlsx.content)).active
    xlsx_rows = [list(row) for row in sheet.iter_rows(values_only=True)]

    assert xlsx_rows[0] == csv_rows[0][:-1]  # every column but the CSV's text-escapes one
    header = xlsx_rows[0]
    by_material = {row[header.index("material")]: (n, dict(zip(header, row, strict=True))) for n, row in
                   enumerate(xlsx_rows[1:], start=2)}  # fmt: skip
    _, pla = by_material["PLA"]
    assert pla["weight_used"] == 250.5
    assert pla["label_weight"] == 1000
    assert pla["cost_per_kg"] == 19.99
    petg_row, petg = by_material["PETG"]
    assert petg["brand"] == "=HYPERLINK(1)"  # a string cell, never a formula
    assert sheet.cell(row=petg_row, column=header.index("brand") + 1).data_type == "s"
    assert petg["color_name"] == "Червоний"


async def _link(client, params=None, headers=None) -> str:
    response = await client.post("/api/v1/inventory/spools/export/link", json=params or {}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["url"]


async def test_spool_link_then_dl(async_client, spools, _scratch):
    url = await _link(async_client, {"material": "PLA", "format": "xlsx"})
    async with _bare_client() as browser:
        first = await browser.get(url)
        again = await browser.get(url)

    assert first.status_code == 200, first.text
    assert first.headers["content-type"].startswith(table_export.XLSX_MEDIA_TYPE)
    assert ".xlsx" in first.headers["content-disposition"]
    assert again.status_code in (401, 404)
    assert "download-failed.txt" in again.headers["content-disposition"]
    assert not _scratch.exists() or list(_scratch.iterdir()) == []


async def test_spool_dl_applies_list_filters(async_client, spools):
    url = await _link(async_client, {"material": "PETG", "colors": ["Червоний"]})
    async with _bare_client() as browser:
        response = await browser.get(url)
    assert response.status_code == 200, response.text
    rows = list(csv.reader(StringIO(response.content.decode("utf-8"))))
    assert len(rows) == 2
    assert "PETG" in rows[1]


async def test_spool_dl_refuses_edited_query(async_client, spools):
    url = await _link(async_client, {"material": "PLA"})
    async with _bare_client() as browser:
        response = await browser.get(url.replace("material=PLA", "material=PETG"))
    assert response.status_code == 404
    assert "download-failed.txt" in response.headers["content-disposition"]


async def test_spool_dl_answers_a_malformed_query_as_a_failed_download(async_client, spools):
    url = await _link(async_client, {"material": "PLA"})
    async with _bare_client() as browser:
        response = await browser.get(url.replace("format=csv", "format=pdf"))
    assert response.status_code == 404
    assert "download-failed.txt" in response.headers["content-disposition"]


async def test_spool_dl_answers_a_failure_while_writing_as_a_failed_download(async_client, spools, monkeypatch):
    url = await _link(async_client, {"material": "PLA"})

    async def broken(*_args, **_kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr("backend.app.api.routes.inventory.write_spool_export", broken)
    async with _bare_client() as browser:
        response = await browser.get(url)

    assert response.status_code == 500
    assert "download-failed.txt" in response.headers["content-disposition"]
    assert "database" not in response.text


async def test_spool_dl_refuses_after_inventory_read_lost(async_client, db_session, spools):
    await _user(db_session, "taras", ["inventory:read"])
    url = await _link(async_client, {}, headers=await _jwt("taras"))
    group = (await db_session.execute(select(Group).where(Group.name == "grp-taras"))).scalar_one()
    group.permissions = []
    await db_session.commit()

    async with _bare_client() as browser:
        response = await browser.get(url)

    assert response.status_code in (401, 403)
    assert "download-failed.txt" in response.headers["content-disposition"]


async def test_spool_link_refuses_api_key(db_session, async_client, spools):
    admin = (await db_session.execute(select(User).where(User.username == "test_admin"))).scalar_one()
    raw = await _key(db_session, admin, can_read_status=True)
    async with _bare_client() as client:
        link = await client.post("/api/v1/inventory/spools/export/link", json={}, headers={"X-API-Key": raw})
        header_door = await client.get("/api/v1/inventory/spools/export", headers={"X-API-Key": raw})
    assert link.status_code == 403
    assert header_door.status_code == 200, header_door.text
