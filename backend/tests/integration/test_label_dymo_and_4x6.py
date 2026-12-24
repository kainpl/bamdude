"""DYMO's own label sizes and a 4 × 6 inch page (upstream #4032, #4069).

m323 seeds two single-label designs, ``dymo_11352`` (54 × 25 mm) and ``dymo_99012``
(89 × 36 mm), and corrects the hint of the 62 × 29 one, which is Brother's DK-11209 and no
DYMO stock. A sheet may stand on 4 × 6 inch thermal stock.
"""

from __future__ import annotations

import re

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.migrations import m323_dymo_label_designs as m323
from backend.app.models.label_template import LabelTemplate
from backend.app.models.spool import Spool
from backend.app.services.label_seed import BUILTIN_TEMPLATES, DYMO_TEMPLATES
from backend.app.services.label_template import LabelTemplateSpec, design_problems

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

SIZES = {"dymo_11352": (54.0, 25.0), "dymo_99012": (89.0, 36.0)}
BOX = next(row for row in BUILTIN_TEMPLATES if row["builtin_key"] == "box_62x29")


def _pages_mm(pdf: bytes) -> list[tuple[float, float]]:
    boxes = re.findall(rb"/MediaBox \[ 0 0 ([\d.]+) ([\d.]+) \]", pdf)
    return [(round(float(w) * 25.4 / 72, 1), round(float(h) * 25.4 / 72, 1)) for w, h in boxes]


@pytest.fixture
async def spool_id(db_session: AsyncSession) -> int:
    spool = Spool(
        material="PLA", subtype="Matte", brand="Polymaker", color_name="Ivory", rgba="F5E6D3FF", label_weight=1000
    )
    db_session.add(spool)
    await db_session.commit()
    return spool.id


@pytest.fixture
def sessions(test_engine):
    return async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


class TestDymo:
    @pytest.mark.parametrize("name", SIZES)
    async def test_the_name_prints_its_size_with_or_without_the_row(
        self, async_client: AsyncClient, spool_id, sessions, name
    ):
        for seeded in (False, True):
            if seeded:
                await m323.seed(sessions)
            answer = await async_client.post(
                "/api/v1/inventory/labels", json={"spools": [{"id": spool_id}], "template": name}
            )
            assert answer.status_code == 200, answer.text
            assert _pages_mm(answer.content) == [SIZES[name]]

    async def test_the_designs_are_sound(self):
        assert {row["builtin_key"]: (row["width_mm"], row["height_mm"]) for row in DYMO_TEMPLATES} == SIZES
        for row in DYMO_TEMPLATES:
            spec = LabelTemplateSpec(**{key: value for key, value in row.items() if key != "builtin_key"})
            assert design_problems(spec) == []
            for element in row["elements"]:
                assert element["x_mm"] + element["w_mm"] <= row["width_mm"] + 0.01
                assert element["y_mm"] + element["h_mm"] <= row["height_mm"] + 0.01

    async def test_the_seed_runs_once_and_offers_them_as_spool_designs(self, async_client: AsyncClient, sessions):
        await m323.seed(sessions)
        await m323.seed(sessions)
        rows = [r for r in (await async_client.get("/api/v1/label-templates")).json() if r["builtin_key"] in SIZES]
        assert sorted(r["builtin_key"] for r in rows) == sorted(SIZES)
        assert {(r["subject"], r["target"]) for r in rows} == {("spool", "driver")}

    async def test_the_box_hint_no_longer_promises_dymo_and_an_edited_one_is_kept(self, sessions):
        async with sessions() as db:
            db.add(LabelTemplate(**{**BOX, "description": m323.OLD_BOX_DESCRIPTION}))
            await db.commit()
        await m323.seed(sessions)
        async with sessions() as db:
            hint = await db.scalar(select(LabelTemplate.description).where(LabelTemplate.builtin_key == "box_62x29"))
            assert hint == BOX["description"]
            assert "dymo" not in hint.lower()
            await db.execute(
                update(LabelTemplate).where(LabelTemplate.builtin_key == "box_62x29").values(description="My shelf")
            )
            await db.commit()
        await m323.seed(sessions)
        async with sessions() as db:
            hint = await db.scalar(select(LabelTemplate.description).where(LabelTemplate.builtin_key == "box_62x29"))
        assert hint == "My shelf"


SHEET_4X6 = {
    "name": "Thermal 4 x 6",
    "page_size": "4x6",
    "cell_width_mm": 48.0,
    "cell_height_mm": 36.0,
    "cols": 2,
    "rows": 4,
    "margin_top_mm": 3.0,
    "margin_left_mm": 2.0,
    "gap_x_mm": 1.0,
    "gap_y_mm": 0.5,
}


class TestThermalPage:
    async def test_a_sheet_on_4x6_stock_prints_on_that_page(self, async_client: AsyncClient, spool_id):
        created = await async_client.post("/api/v1/label-templates/sheets", json=SHEET_4X6)
        assert created.status_code == 201, created.text
        assert created.json()["page_size"] == "4x6"
        printed = await async_client.post(
            "/api/v1/inventory/labels", json={"spools": [{"id": spool_id}], "sheet_id": created.json()["id"]}
        )
        assert printed.status_code == 200, printed.text
        assert _pages_mm(printed.content) == [(101.6, 152.4)]

    async def test_a_grid_too_wide_for_it_is_named_as_paper(self, async_client: AsyncClient):
        checked = await async_client.post("/api/v1/label-templates/sheets/check", json={**SHEET_4X6, "cols": 3})
        assert checked.status_code == 200, checked.text
        assert "4 × 6″ is 101.6mm" in checked.json()["problems"][0]
