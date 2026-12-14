"""An order label (upstream #3655, spec G04 N30 G1–G5).

A design names its subject; an order's label says what the order page shows the person printing
it – the customer, the counts, the last print they may see – and goes out as a PDF, pictures or
onto a label printer, whose job keeps the order's id without holding the order.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import get_password_hash
from backend.app.models.archive import PrintArchive
from backend.app.models.customer import Customer
from backend.app.models.group import Group
from backend.app.models.label_device import LabelDevice, LabelJob
from backend.app.models.label_template import LabelSheet, LabelTemplate
from backend.app.models.printer import Printer
from backend.app.models.product import Product, ProductPart
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.services import line_config
from backend.app.services.label_seed import BUILTIN_SHEETS, BUILTIN_TEMPLATES, ORDER_TEMPLATE
from backend.app.services.order_labels import ArchiveReach, order_label_contexts
from backend.tests.auth_helpers import mint_test_access

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

LABELS = "/api/v1/order-labels"
TEMPLATES = "/api/v1/label-templates"
KYIV = ZoneInfo("Europe/Kyiv")


class _Entry:
    def __init__(self, project_id: int, quantity: int | None = None, note: str | None = None) -> None:
        self.project_id, self.quantity, self.note = project_id, quantity, note


async def _order(db: AsyncSession, *, name: str = "Desk organisers", quantity: int = 6) -> Project:
    buyer = Customer(name="Acme Ltd", kind="company")
    product = Product(name="Organiser")
    db.add_all([buyer, product])
    await db.flush()
    db.add(ProductPart(product_id=product.id, kind="printed", name="tray", name_key="tray", qty_per_unit=1))
    order = Project(name=name, status="active", customer_id=buyer.id, color="#3B82F6", due_date=datetime(2026, 12, 20))
    db.add(order)
    await db.flush()
    line = ProjectLine(project_id=order.id, product_id=product.id, quantity=quantity, mode="product", sort_order=0)
    db.add(line)
    await db.flush()
    await line_config.seed_line(db, line, choices=None, counts=None)
    await db.commit()
    await db.refresh(order)
    return order


async def _order_design(db: AsyncSession) -> LabelTemplate:
    row = LabelTemplate(**ORDER_TEMPLATE)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def _person(db: AsyncSession, name: str, permissions: list[str]) -> tuple[User, dict[str, str]]:
    group = Group(name=f"{name} group", permissions=permissions)
    user = User(username=name, password_hash=get_password_hash("TestPass123!"), role="user")
    db.add_all([group, user])
    await db.commit()
    await db.refresh(group)
    await db.refresh(user)
    await db.execute(
        text("INSERT INTO user_groups (user_id, group_id) VALUES (:uid, :gid)"), {"uid": user.id, "gid": group.id}
    )
    await db.commit()
    return user, {"Authorization": f"Bearer {await mint_test_access(db, user=user)}"}


async def _network_printer(db: AsyncSession) -> LabelDevice:
    db.add(Settings(key="device_labels_enabled", value="true"))
    device = LabelDevice(
        installation_id=f"net:{uuid.uuid4()}",
        driver="brother_ql",
        transport="network",
        address="127.0.0.1:9100",
        model="QL-820NWB",
        media="62",
        enabled=True,
        density=3,
        dots_per_mm=300 / 25.4,
        printer_reachable=False,
    )
    db.add(device)
    await db.commit()
    await db.refresh(device)
    return device


# ── What it says (G2) ────────────────────────────────────────────────────────


async def test_an_order_label_says_what_the_order_page_shows(db_session: AsyncSession):
    order = await _order(db_session)

    [context] = await order_label_contexts(
        db_session,
        [_Entry(order.id, quantity=24, note=" Bag 2 of 3 ")],
        reach=ArchiveReach(),
        tz=KYIV,
        deeplink_base="https://farm.example",
    )

    assert context["order_id"] == str(order.id)
    assert context["order_code"] == f"OR-{order.id:04d}"
    assert context["order_name"] == "Desk organisers"
    assert context["customer"] == "Acme Ltd"
    # A calendar date: the day the form wrote, never moved into a time zone.
    assert context["due_date"] == "2026-12-20"
    assert (context["quantity"], context["order_note"]) == ("24", "Bag 2 of 3")
    assert (context["parts_ordered"], context["parts_printed"]) == ("6", "0")
    assert context["order_link"] == f"https://farm.example/projects/{order.id}"
    assert context["order_color"] == "3B82F6"
    assert context["last_print_date"] == ""


async def test_the_last_print_is_dated_among_the_prints_the_caller_may_see(db_session: AsyncSession):
    order = await _order(db_session)
    near = Printer(name="Near", serial_number="N30NEAR", ip_address="192.0.2.30", access_code="00000000")
    far = Printer(name="Far", serial_number="N30FAR", ip_address="192.0.2.31", access_code="00000000")
    mine, _ = await _person(db_session, "maker", [])
    db_session.add_all([near, far])
    await db_session.flush()

    def archive(printer: Printer, ended: datetime, **fields) -> PrintArchive:
        values = {
            "filename": "tray.3mf",
            "file_path": "",
            "file_size": 0,
            "status": "completed",
            "project_id": order.id,
            "printer_id": printer.id,
            "completed_at": ended,
        }
        values.update(fields)
        return PrintArchive(**values)

    db_session.add_all(
        [
            # 22:30 UTC on the 10th is the 11th in Kyiv.
            archive(near, datetime(2026, 12, 10, 22, 30), created_by_id=mine.id),
            archive(far, datetime(2026, 12, 13, 9, 0)),
            # Neither a failed print nor a trashed one dates the label.
            archive(near, datetime(2026, 12, 14, 9, 0), status="failed"),
            archive(near, datetime(2026, 12, 14, 10, 0), deleted_at=datetime(2026, 12, 14, 11, 0)),
        ]
    )
    await db_session.commit()

    async def day(reach: ArchiveReach) -> str:
        [context] = await order_label_contexts(
            db_session, [_Entry(order.id)], reach=reach, tz=KYIV, deeplink_base="https://farm.example"
        )
        return context["last_print_date"]

    assert await day(ArchiveReach()) == "2026-12-13"
    assert await day(ArchiveReach(printers=frozenset({near.id}))) == "2026-12-11"
    assert await day(ArchiveReach(owner_id=mine.id)) == "2026-12-11"
    assert await day(ArchiveReach(sees_none=True)) == ""


# ── Printing it (G3, G4) ─────────────────────────────────────────────────────


async def test_an_order_prints_as_a_pdf_with_the_shipped_design(async_client: AsyncClient, db_session):
    order = await _order(db_session)

    printed = await async_client.post(LABELS, json={"orders": [{"project_id": order.id, "quantity": 3}]})

    # No design row at all: the order design BamDude ships stands in.
    assert printed.status_code == 200, printed.text
    assert printed.headers["content-type"] == "application/pdf"
    assert printed.content.startswith(b"%PDF")


async def test_copies_and_a_sheet_from_its_first_free_cell(async_client: AsyncClient, db_session):
    order = await _order(db_session)
    design = await _order_design(db_session)
    sheet = LabelSheet(**BUILTIN_SHEETS[0])
    db_session.add(sheet)
    await db_session.commit()

    printed = await async_client.post(
        LABELS,
        json={
            "orders": [{"project_id": order.id}],
            "template_id": design.id,
            "sheet_id": sheet.id,
            "starting_position": 4,
            "copies": 3,
        },
    )
    too_many = await async_client.post(
        LABELS, json={"orders": [{"project_id": order.id}] * 30, "template_id": design.id, "copies": 20}
    )

    assert printed.status_code == 200, printed.text
    assert too_many.status_code == 422


async def test_a_spool_design_is_refused_for_an_order_and_an_order_design_for_a_spool(
    async_client: AsyncClient, db_session
):
    from backend.app.models.spool import Spool

    order = await _order(db_session)
    spool_design = LabelTemplate(**BUILTIN_TEMPLATES[2])
    order_design = await _order_design(db_session)
    spool = Spool(material="PLA", brand="Polymaker", color_name="Ivory")
    db_session.add_all([spool_design, spool])
    await db_session.commit()

    on_order = await async_client.post(
        LABELS, json={"orders": [{"project_id": order.id}], "template_id": spool_design.id}
    )
    on_spool = await async_client.post(
        "/api/v1/inventory/labels", json={"spools": [{"id": spool.id}], "template_id": order_design.id}
    )

    assert on_order.status_code == 422
    assert on_order.json()["detail"]["error"] == "wrong_label_subject"
    assert on_spool.status_code == 422
    assert on_spool.json()["detail"]["error"] == "wrong_label_subject"


async def test_a_seeded_spool_design_turned_into_an_order_one_answers_no_spool_name(
    async_client: AsyncClient, db_session
):
    from backend.app.models.spool import Spool

    box = LabelTemplate(**BUILTIN_TEMPLATES[2])
    box.subject = "order"
    spool = Spool(material="PLA", brand="Polymaker", color_name="Ivory")
    db_session.add_all([box, spool])
    await db_session.commit()

    printed = await async_client.post(
        "/api/v1/inventory/labels", json={"spools": [{"id": spool.id}], "template": BUILTIN_TEMPLATES[2]["builtin_key"]}
    )

    # The shipped box label stands in, as it does for a deleted row.
    assert printed.status_code == 200, printed.text


async def test_an_order_that_is_not_there_is_a_404(async_client: AsyncClient, db_session):
    printed = await async_client.post(LABELS, json={"orders": [{"project_id": 98765}]})

    assert printed.status_code == 404


async def test_one_order_saves_as_one_picture_and_several_as_a_zip(async_client: AsyncClient, db_session):
    first = await _order(db_session, name="First")
    second = await _order(db_session, name="Second")

    one = await async_client.post(f"{LABELS}/png", json={"orders": [{"project_id": first.id}], "dpi": 203})
    two = await async_client.post(
        f"{LABELS}/png", json={"orders": [{"project_id": first.id}, {"project_id": second.id}], "dpi": 203}
    )

    assert one.status_code == 200, one.text
    assert one.headers["content-type"] == "image/png"
    assert two.status_code == 200, two.text
    assert two.headers["content-type"] == "application/zip"


async def test_a_label_printer_job_keeps_its_order_and_outlives_it(async_client: AsyncClient, db_session):
    order = await _order(db_session)
    await _order_design(db_session)
    device = await _network_printer(db_session)

    queued = await async_client.post(
        f"{LABELS}/jobs", json={"device_id": device.id, "orders": [{"project_id": order.id, "quantity": 12}]}
    )
    preview = await async_client.post(
        f"{LABELS}/jobs/preview", json={"device_id": device.id, "order": {"project_id": order.id}}
    )

    assert queued.status_code == 201, queued.text
    [job] = queued.json()
    assert (job["project_id"], job["spool_id"]) == (order.id, None)
    assert preview.status_code == 200, preview.text
    assert preview.headers["content-type"] == "image/png"

    await db_session.delete(await db_session.get(Project, order.id))
    await db_session.commit()
    kept = (await db_session.execute(select(LabelJob).where(LabelJob.id == job["id"]))).scalar_one()
    assert (kept.project_id, kept.status) == (order.id, "queued")


# ── Rights (G5) ──────────────────────────────────────────────────────────────


async def test_an_order_reader_prints_and_sees_the_catalogue(async_client: AsyncClient, db_session):
    order = await _order(db_session)
    design = await _order_design(db_session)
    _, reader = await _person(db_session, "reader", ["orders:read"])

    printed = await async_client.post(LABELS, json={"orders": [{"project_id": order.id}]}, headers=reader)
    designs = await async_client.get(TEMPLATES, headers=reader)

    assert printed.status_code == 200, printed.text
    assert designs.status_code == 200, designs.text
    assert design.id in [row["id"] for row in designs.json()]


async def test_a_label_printer_needs_the_queue_s_right_as_well(async_client: AsyncClient, db_session):
    order = await _order(db_session)
    await _order_design(db_session)
    device = await _network_printer(db_session)
    _, reader = await _person(db_session, "reader", ["orders:read"])
    _, queuer = await _person(db_session, "queuer", ["label_jobs:create"])
    _, both = await _person(db_session, "both", ["orders:read", "label_jobs:create"])
    body = {"device_id": device.id, "orders": [{"project_id": order.id}]}

    assert (await async_client.post(f"{LABELS}/jobs", json=body, headers=reader)).status_code == 403
    assert (await async_client.post(f"{LABELS}/jobs", json=body, headers=queuer)).status_code == 403
    assert (await async_client.post(LABELS, json={"orders": body["orders"]}, headers=queuer)).status_code == 403
    queued = await async_client.post(f"{LABELS}/jobs", json=body, headers=both)
    assert queued.status_code == 201, queued.text


# ── The design (G1) ──────────────────────────────────────────────────────────


async def test_each_subject_has_its_own_vocabulary(async_client: AsyncClient):
    spool = await async_client.get(f"{TEMPLATES}/placeholders")
    order = await async_client.get(f"{TEMPLATES}/placeholders", params={"subject": "order"})
    unknown = await async_client.get(f"{TEMPLATES}/placeholders", params={"subject": "printer"})

    spool_keys = {row["key"] for row in spool.json()}
    order_keys = {row["key"] for row in order.json()}
    assert "remaining_g" in spool_keys and "order_code" not in spool_keys
    assert {"order_code", "customer", "quantity", "order_link", "order_color"} <= order_keys
    assert not spool_keys & order_keys
    assert unknown.status_code == 422


async def test_a_design_keeps_its_subject_when_a_client_does_not_name_it(async_client: AsyncClient):
    body = {
        "name": "Bag label",
        "width_mm": 58.0,
        "height_mm": 22.0,
        "subject": "order",
        "elements": [{"type": "text", "x_mm": 1, "y_mm": 1, "w_mm": 30, "h_mm": 4, "content": "{order_code}"}],
    }
    created = await async_client.post(TEMPLATES, json=body)
    design_id = created.json()["id"]
    renamed = await async_client.put(f"{TEMPLATES}/{design_id}", json={**body, "name": "Bag", "subject": None})
    copied = await async_client.post(f"{TEMPLATES}/{design_id}/duplicate")
    plain = await async_client.post(TEMPLATES, json={**body, "name": "Spool", "subject": None, "elements": []})

    assert created.status_code == 201, created.text
    assert created.json()["subject"] == "order"
    assert renamed.json()["subject"] == "order"
    assert copied.json()["subject"] == "order"
    assert plain.json()["subject"] == "spool"


async def test_an_order_design_s_swatch_takes_the_order_colour(async_client: AsyncClient):
    swatch = {"type": "swatch", "x_mm": 1, "y_mm": 1, "w_mm": 5, "h_mm": 5}
    body = {"name": "Coloured", "width_mm": 58.0, "height_mm": 22.0, "subject": "order"}

    refused = await async_client.post(TEMPLATES, json={**body, "elements": [swatch]})
    taken = await async_client.post(TEMPLATES, json={**body, "elements": [{**swatch, "content": "{order_color}"}]})

    # A spool's colour field on an order design would pour its braces into the block.
    assert refused.status_code == 422
    assert taken.status_code == 201, taken.text


# ── m306 ─────────────────────────────────────────────────────────────────────


class TestMigration:
    async def test_the_columns_are_added_once_and_a_design_stays_a_spool_s(self):
        from sqlalchemy.ext.asyncio import create_async_engine

        from backend.app.migrations import m306_order_labels as m306

        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as conn:
                await conn.exec_driver_sql("CREATE TABLE label_templates (id INTEGER PRIMARY KEY, name VARCHAR(120))")
                await conn.exec_driver_sql("CREATE TABLE label_jobs (id INTEGER PRIMARY KEY, spool_id INTEGER)")
                await conn.exec_driver_sql("INSERT INTO label_templates (name) VALUES ('Box')")
                await m306.upgrade(conn)
                await m306.upgrade(conn)
                assert (await conn.exec_driver_sql("SELECT subject FROM label_templates")).scalar_one() == "spool"
                await conn.exec_driver_sql("INSERT INTO label_jobs (spool_id, project_id) VALUES (NULL, 7)")
        finally:
            await engine.dispose()

    async def test_the_order_design_is_seeded_once_and_fits_every_shipped_stock(self, test_engine):
        from sqlalchemy.ext.asyncio import async_sessionmaker

        from backend.app.migrations import m306_order_labels as m306
        from backend.app.services import label_network
        from backend.app.services.label_template import fits_within

        sessions = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
        await m306.seed(sessions)
        await m306.seed(sessions)
        async with sessions() as db:
            rows = (
                (await db.execute(select(LabelTemplate).where(LabelTemplate.builtin_key == "order_58x22")))
                .scalars()
                .all()
            )
        assert len(rows) == 1
        design = rows[0]
        assert (design.width_mm, design.height_mm, design.subject, design.target) == (58.0, 22.0, "order", "thermal")
        for sheet in BUILTIN_SHEETS:
            assert fits_within(58.0, 22.0, sheet["cell_width_mm"], sheet["cell_height_mm"]), sheet["name"]
        assert label_network.placement(58.0, 22.0, label_network.medium("62")) == "as_drawn"
        assert label_network.placement(58.0, 22.0, label_network.medium("62x29")) == "as_drawn"
