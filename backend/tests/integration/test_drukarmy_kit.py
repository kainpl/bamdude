"""One kit of what a take is of: the plates of it, and how long it prints (spec drukarmy-quality, §1, §4).

The plates are the planner's own. ``shop`` is the product of ``order_shop``: a body and a lid, ten of them ordered.
The same tests run on PostgreSQL (``test_drukarmy_kit_postgres.py``).
"""

from __future__ import annotations

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.product import Product
from backend.app.models.project_line import ProjectLine
from backend.app.services import drukarmy_kit, drukarmy_takes
from backend.tests.integration.order_shop import Shop, shop, storage  # noqa: F401
from backend.tests.integration.test_drukarmy_takes import API
from backend.tests.integration.test_library_folder_ownership import _make_user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

WHOLE = {"body.stl": 1, "lid.stl": 1}


async def taken(shop: Shop, line: ProjectLine | None = None):  # noqa: F811
    """A take the line was made of."""
    theirs = await shop.theirs("body.stl", shop.body)
    return await shop.taken(await shop.person(f"maker{shop.sets}"), [(theirs, 1)], line)


async def kit(shop: Shop, line: ProjectLine | None = None, sees=lambda file: True):  # noqa: F811
    return await read(shop, await taken(shop, line), sees)


async def read(shop: Shop, row, sees=lambda file: True):  # noqa: F811
    """As a request does: by a session of its own."""
    await shop.db.commit()
    async with AsyncSession(shop.db.bind) as db:
        return await drukarmy_kit.of_order(db, row, sees)


async def plates(shop: Shop, line: ProjectLine | None = None, **how) -> dict[int, int]:  # noqa: F811
    """The library files of it, and how many times each prints."""
    return {row.library_file_id: row.count for row in (await kit(shop, line, **how)).rows}


async def prints(shop: Shop, objects: dict[str, int], status: str, line: ProjectLine | None = None):  # noqa: F811
    line = line or shop.line
    row = PrintArchive(filename="п.3mf", file_path="", file_size=0, source_content_hash="a" * 64, status=status)
    row.project_id, row.project_line_id, row.completed_at = line.project_id, line.id, drukarmy_takes._now()
    shop.db.add(row)
    await shop.db.flush()
    for key, count in objects.items():
        shop.db.add(PrintArchivePart(archive_id=row.id, name=key, name_key=key, quantity=count))
    await shop.db.commit()


async def queued(shop: Shop, file_id: int, line: ProjectLine):  # noqa: F811
    job = {"library_file_id": file_id, "plate_id": 1, "project_id": line.project_id, "project_line_id": line.id}
    shop.db.add(AutoQueueItem(status="pending", **job))
    await shop.db.commit()


# --- the plates ----------------------------------------------------------------------------------------


async def test_one_kit_of_twenty(shop):  # noqa: F811
    """The line's own plates: its counts of the parts, its material, the printers of its order."""
    _, line = await shop.order_of(shop.product, 20, counts={shop.lid.id: 2}, material="PETG")
    await shop.sliced({"body.stl": 1, "lid.stl": 2})  # of PLA
    body, lid = await shop.sliced({"body.stl": 1}, material="PETG"), await shop.sliced({"lid.stl": 1}, material="PETG")
    found = await kit(shop, line)
    assert {row.library_file_id: row.count for row in found.rows} == {body.id: 1, lid.id: 2}
    assert (found.line_id, found.others, found.busy) == (line.id, [], False)
    (await shop.db.get(type(shop.order), line.project_id)).printer_resources = {"models": ["P1S"], "printer_ids": None}
    await shop.db.commit()
    assert await plates(shop, line) == {}


async def test_a_plate_of_four_kits(shop):  # noqa: F811
    """Nothing smaller is there: it is printed whole."""
    four = await shop.sliced({"body.stl": 4, "lid.stl": 4})
    assert await plates(shop) == {four.id: 1}
    one = await shop.sliced(WHOLE)
    assert await plates(shop) == {one.id: 1}


async def test_a_returned_kit_is_printed_again(shop):  # noqa: F811
    one = await shop.sliced(WHOLE)
    await prints(shop, WHOLE, "completed")
    assert await plates(shop) == {one.id: 1}
    await prints(shop, {"body.stl": 20, "lid.stl": 20}, "completed")
    assert await plates(shop) == {one.id: 1}


async def test_a_part_not_sliced(shop):  # noqa: F811
    await shop.sliced({"body.stl": 1})
    await shop.model("lid.stl")
    found = await kit(shop)
    assert (found.rows, found.minutes, found.line_id) == ([], None, shop.line.id)


async def test_a_file_its_reader_may_not_see(shop):  # noqa: F811
    hidden, seen = await shop.sliced(WHOLE), await shop.sliced({"body.stl": 2, "lid.stl": 2})
    assert await plates(shop, sees=lambda file: file.id != hidden.id) == {seen.id: 1}


async def test_the_other_lines_of_the_product(shop):  # noqa: F811
    other = Product(name="Інше")
    shop.db.add(other)
    await shop.db.flush()
    lines = [ProjectLine(project_id=shop.order.id, product_id=shop.product.id, quantity=5) for _ in range(2)]
    shop.db.add_all([*lines, ProjectLine(project_id=shop.order.id, product_id=other.id, quantity=5)])
    await shop.db.commit()
    assert (await kit(shop)).others == [line.id for line in lines]


async def test_the_line_is_gone(shop):  # noqa: F811
    await shop.sliced(WHOLE)
    row = await taken(shop)
    await shop.db.execute(delete(ProjectLine).where(ProjectLine.id == shop.line.id))
    await shop.db.commit()
    await shop.db.refresh(row)
    found = await read(shop, row)
    assert (found.line_id, found.others, found.rows, found.minutes, found.busy) == (None, [], [], None, False)


# --- its time -------------------------------------------------------------------------------------------


def lasts(seconds: int | None, objects: dict[str, int]) -> dict:
    """What a sliced file says of its plate."""
    names = [name for name, n in objects.items() for _ in range(n)]
    plate = {"index": 1, "printable_objects": {str(n): name for n, name in enumerate(names, 1)}}
    plate |= {"print_time_seconds": seconds, "filaments": [{"slot_id": 1, "type": "PLA", "used_grams": 10}]}
    return {"meta": {"plates": [plate]}}


@pytest.mark.parametrize(
    "sliced, minutes",
    [
        ([(5660, WHOLE)], 95),  # rounded up
        ([(600, {"body.stl": 1}), (1200, {"lid.stl": 1})], 30),
        ([(600, {"body.stl": 4, "lid.stl": 4})], 3),
        ([(600, {"body.stl": 1, "lid.stl": 4})], 10),  # one kit, and lids that are over
        ([(None, WHOLE)], None),
        ([(600, {"body.stl": 1}), (None, {"lid.stl": 1})], None),
    ],
)
async def test_the_minutes(shop, sliced, minutes):  # noqa: F811
    for seconds, objects in sliced:
        await shop.sliced(objects, **lasts(seconds, objects))
    assert (await kit(shop)).minutes == minutes


async def test_the_minutes_of_several_of_a_part(shop):  # noqa: F811
    _, line = await shop.order_of(shop.product, 20, counts={shop.lid.id: 2})
    for objects in ({"body.stl": 1}, {"lid.stl": 1}):
        await shop.sliced(objects)  # 600 s each
    assert (await kit(shop, line)).minutes == 30


# --- something of it is coming already --------------------------------------------------------------------


async def test_busy(shop):  # noqa: F811
    one = await shop.sliced(WHOLE)
    _, other = await shop.order_of(shop.product, 3)
    await queued(shop, one.id, other)
    await prints(shop, WHOLE, "printing", other)
    assert (await kit(shop)).busy is False
    await queued(shop, one.id, shop.line)
    assert ((await kit(shop)).busy, await plates(shop)) == (True, {one.id: 1})


async def test_a_job_that_names_no_line(shop):  # noqa: F811
    """It is of the one line that takes it, as the plan has it; of two that do, of neither."""
    one = await shop.sliced(WHOLE)
    job = {"library_file_id": one.id, "plate_id": 1, "project_id": shop.order.id}
    shop.db.add(AutoQueueItem(status="pending", **job))
    await shop.db.commit()
    assert (await kit(shop)).busy
    line = ProjectLine(project_id=shop.order.id, product_id=shop.product.id, quantity=5)
    shop.db.add(line)
    await shop.db.commit()
    assert ((await kit(shop)).busy, (await kit(shop, line)).busy) == (False, False)


async def test_busy_while_it_prints(shop):  # noqa: F811
    await shop.sliced(WHOLE)
    await prints(shop, WHOLE, "printing")
    assert (await kit(shop)).busy is True


# --- the door --------------------------------------------------------------------------------------------


async def test_the_door(shop, committing_client):  # noqa: F811
    one = await shop.sliced(WHOLE)
    path = f"{API}/orders/{shop.order.id}/sample-kit"
    assert (await committing_client.get(path)).status_code == 404  # no order of PrintArmy's
    await taken(shop)
    said = await committing_client.get(path)
    assert said.status_code == 200, said.text
    shown = said.json()
    (row,) = shown.pop("rows")
    assert shown == {"line_id": shop.line.id, "others": [], "minutes": 10, "busy": False}
    assert (row["library_file_id"], row["filename"], row["count"], row["hidden"]) == (one.id, one.filename, 1, False)
    assert {part["name"]: part["count"] for part in row["useful"]} == {"body": 1, "lid": 1}
    reader, _ = await _make_user(committing_client, username="reader", permissions=["orders:read"])
    stranger, _ = await _make_user(committing_client, username="stranger", permissions=["archives:read_all"])
    assert (await committing_client.get(path, headers=reader)).json()["rows"] == []  # it may not see the library's file
    assert (await committing_client.get(path, headers=stranger)).status_code == 403
