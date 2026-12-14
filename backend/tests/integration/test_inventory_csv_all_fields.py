"""The inventory CSV export carries every spool field (N28, upstream #3324 / #3549).

The importable columns lead in their fixed order, every other column of the spool table
follows; the importer reads the tag and preset columns back, keeps a stated weight lock,
refuses a tag another active spool holds, takes a tag off an archived spool and leaves out a
tray UUID no Bambu tag can carry.
"""

import csv
import uuid
from io import StringIO

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.spool import Spool
from backend.app.services.spool_csv import CSV_COLUMNS, export_columns

BAMBU_UUID = uuid.uuid4().hex.upper()


def _upload(text: str):
    return {"file": ("inventory.csv", text.encode("utf-8"), "text/csv")}


def _rows(body: str) -> list[dict[str, str]]:
    return list(csv.DictReader(StringIO(body)))


@pytest.mark.asyncio
@pytest.mark.integration
class TestExportEveryField:
    async def test_header_is_the_importable_columns_then_the_rest(self, async_client: AsyncClient, db_session):
        db_session.add(Spool(material="PLA", brand="X", color_name="Red"))
        await db_session.commit()

        response = await async_client.get("/api/v1/inventory/spools/export")

        assert response.status_code == 200, response.text
        header = next(csv.reader(StringIO(response.text)))
        assert header[: len(CSV_COLUMNS)] == CSV_COLUMNS
        assert header[:-1] == export_columns()
        for column in ("created_at", "weight_used_baseline", "last_scale_weight", "filament_family_id"):
            assert column in header
        assert "archived_at" not in header

    async def test_tag_fields_and_lock_are_written(self, async_client: AsyncClient, db_session):
        db_session.add(
            Spool(
                material="PLA",
                brand="Bambu Lab",
                color_name="Red",
                tag_uid="04A3B2C1",
                tray_uuid=BAMBU_UUID,
                core_weight=180,
                weight_locked=False,
                slicer_filament="GFA00",
            )
        )
        await db_session.commit()

        row = _rows((await async_client.get("/api/v1/inventory/spools/export")).text)[0]

        assert row["tag_uid"] == "04A3B2C1"
        assert row["tray_uuid"] == BAMBU_UUID
        assert row["core_weight"] == "180"
        assert row["weight_locked"] == "False"
        assert row["slicer_filament"] == "GFA00"

    async def test_export_only_number_takes_the_comma_decimal(self, async_client: AsyncClient, db_session):
        db_session.add(Spool(material="PLA", brand="X", color_name="Red", weight_used_baseline=12.5))
        await db_session.commit()

        response = await async_client.get("/api/v1/inventory/spools/export?delimiter=semicolon&decimal=comma")

        row = list(csv.DictReader(StringIO(response.text), delimiter=";"))[0]
        assert row["weight_used_baseline"] == "12,5"


@pytest.mark.asyncio
@pytest.mark.integration
class TestImportTagFields:
    async def test_export_round_trip_keeps_the_tag(self, async_client: AsyncClient, db_session: AsyncSession):
        spool = Spool(material="PLA", brand="Bambu Lab", color_name="Red", tag_uid="04A3B2C1", tray_uuid=BAMBU_UUID)
        db_session.add(spool)
        await db_session.commit()
        exported = (await async_client.get("/api/v1/inventory/spools/export")).text
        spool.archived_at = spool.created_at
        await db_session.commit()

        preview = (
            await async_client.post("/api/v1/inventory/spools/import?dry_run=true", files=_upload(exported))
        ).json()
        assert preview["valid_count"] == 1, preview
        assert any("Export-only columns not imported" in w for w in preview["warnings"])
        assert not any("unknown columns" in w for w in preview["warnings"])

        result = await async_client.post("/api/v1/inventory/spools/import", files=_upload(exported))
        assert result.json()["created"] == 1, result.text

        db_session.expire_all()
        spools = (await db_session.execute(select(Spool).order_by(Spool.id))).scalars().all()
        archived, imported = spools
        # The archived spool gave its tag to the imported one, as link-tag recycles it.
        assert archived.tag_uid is None and archived.tray_uuid is None
        assert imported.tag_uid == "04A3B2C1" and imported.tray_uuid == BAMBU_UUID

    async def test_tag_is_normalised(self, async_client: AsyncClient, db_session):
        text = "material,tag_uid\nPLA,04:a3:b2:c1\n"
        assert (await async_client.post("/api/v1/inventory/spools/import", files=_upload(text))).json()["created"] == 1
        spool = (await db_session.execute(select(Spool))).scalar_one()
        assert spool.tag_uid == "04A3B2C1"

    async def test_tag_of_an_active_spool_fails_the_row(self, async_client: AsyncClient, db_session):
        holder = Spool(material="PLA", brand="X", color_name="Red", tag_uid="04A3B2C1")
        db_session.add(holder)
        await db_session.commit()

        preview = (
            await async_client.post(
                "/api/v1/inventory/spools/import?dry_run=true", files=_upload("material,tag_uid\nPLA,04a3b2c1\n")
            )
        ).json()

        assert preview["error_count"] == 1
        assert f"already linked to spool #{holder.id}" in preview["rows"][0]["reason"]

    async def test_tag_repeated_in_the_file_fails_the_later_row(self, async_client: AsyncClient):
        text = "material,tag_uid\nPLA,04A3B2C1\nPETG,04a3b2c1\n"
        preview = (await async_client.post("/api/v1/inventory/spools/import?dry_run=true", files=_upload(text))).json()
        assert [r["status"] for r in preview["rows"]] == ["valid", "error"]
        assert "already on row 1" in preview["rows"][1]["reason"]

    async def test_foreign_tray_uuid_is_left_out(self, async_client: AsyncClient, db_session):
        # "PLA Matte" as hex: what an NFC reader that took the wrong tag blocks sends.
        foreign = "504C41204D61747465000000000000AB"
        text = f"material,tag_uid,tray_uuid\nPLA,04A3B2C1,{foreign}\n"
        preview = (await async_client.post("/api/v1/inventory/spools/import?dry_run=true", files=_upload(text))).json()
        assert preview["valid_count"] == 1
        assert any("not a Bambu tray UUID" in w for w in preview["warnings"])

        await async_client.post("/api/v1/inventory/spools/import", files=_upload(text))
        spool = (await db_session.execute(select(Spool))).scalar_one()
        assert spool.tag_uid == "04A3B2C1" and spool.tray_uuid is None

    async def test_stated_weight_lock_is_kept(self, async_client: AsyncClient, db_session):
        text = "material,weight_used,weight_locked\nPLA,100,false\nPETG,100,\n"
        await async_client.post("/api/v1/inventory/spools/import", files=_upload(text))
        spools = (await db_session.execute(select(Spool).order_by(Spool.id))).scalars().all()
        # Stated false stays unlocked; no statement locks an entered used weight, as before.
        assert [s.weight_locked for s in spools] == [False, True]

    async def test_bad_weight_lock_fails_the_row(self, async_client: AsyncClient):
        text = "material,weight_locked\nPLA,maybe\n"
        preview = (await async_client.post("/api/v1/inventory/spools/import?dry_run=true", files=_upload(text))).json()
        assert preview["error_count"] == 1
        assert "weight_locked must be true or false" in preview["rows"][0]["reason"]

    async def test_too_long_preset_fails_the_row(self, async_client: AsyncClient):
        limit = Spool.__table__.c["slicer_filament"].type.length
        text = f"material,slicer_filament\nPLA,{'G' * (limit + 1)}\n"
        preview = (await async_client.post("/api/v1/inventory/spools/import?dry_run=true", files=_upload(text))).json()
        assert preview["error_count"] == 1
        assert f"slicer_filament is longer than {limit} characters" in preview["rows"][0]["reason"]

    async def test_tag_linked_after_the_preview_fails_at_import(
        self, async_client: AsyncClient, db_session: AsyncSession, monkeypatch
    ):
        # The rows are judged again under the import's lock: a tag linked between the
        # preview and the write fails its row instead of giving two spools one tag.
        from backend.app.services import spool_csv

        real_persist = spool_csv.persist_import

        async def link_first(db, rows):
            db.add(Spool(material="PLA", brand="Y", color_name="Blue", tag_uid="04A3B2C1"))
            await db.flush()
            return await real_persist(db, rows)

        monkeypatch.setattr("backend.app.api.routes.inventory.persist_import", link_first)

        result = (
            await async_client.post(
                "/api/v1/inventory/spools/import", files=_upload("material,tag_uid\nPLA,04A3B2C1\n")
            )
        ).json()

        assert result["created"] == 0
        assert result["errors"] == 1
        assert "already linked to spool #" in result["error_rows"][0]["reason"]
