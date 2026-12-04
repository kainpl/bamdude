"""A queued job is counted by the bytes it will print (spec library-file-new-version r3, §3).

``plan_engine.recipes_for_job`` is the one reader: a job on the file's current bytes reads the current slice, as
before; a job still holding the previous version's bytes is read from its own snapshot, through the plate pairs
the version recorded, so the plan neither over- nor under-counts work already queued.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from backend.app.models.library import LibraryFile
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.models.queue_source import QueueSource
from backend.app.services import plan_engine
from backend.app.services.plan_engine import JobRef
from backend.app.services.product_composition import recipes_for_products

pytestmark = pytest.mark.integration

CURRENT = "c" * 64
OLD = "a" * 64
OLDER = "b" * 64


def plate(index: int, *names: str) -> dict:
    return {
        "index": index,
        "printable_objects": {str(i + 1): name for i, name in enumerate(names)},
        "print_time_seconds": 100,
    }


async def a_file(db, plates: list[dict], file_hash: str = CURRENT) -> LibraryFile:
    file = LibraryFile(
        filename="lid.gcode.3mf",
        file_path="/x/lid.gcode.3mf",
        file_hash=file_hash,
        file_size=1,
        file_type="gcode",
        file_metadata={"plates": plates},
    )
    db.add(file)
    await db.flush()
    return file


async def a_product(db, name: str, file: LibraryFile, plate_indices: list[int], parts: list[str]) -> Product:
    product = Product(name=name)
    db.add(product)
    await db.flush()
    for key in parts:
        db.add(ProductPart(product_id=product.id, name=key, name_key=key, qty_per_unit=1))
    for index in plate_indices:
        db.add(ProductPlate(product_id=product.id, library_file_id=file.id, plate_index=index))
    await db.flush()
    return product


async def a_source(db, sha: str, plates: list[dict] | None) -> QueueSource:
    source = QueueSource(sha256=sha, size_bytes=1, relative_path=f"q/{sha}.3mf", format="3mf")
    if plates is not None:
        source.plate_metadata = {"plates": plates}
        source.metadata_version = 1
    db.add(source)
    await db.flush()
    return source


async def index_for(db, jobs: list[JobRef]) -> plan_engine.JobRecipeIndex:
    products = (
        (await db.execute(select(Product).options(selectinload(Product.plates), selectinload(Product.parts))))
        .scalars()
        .all()
    )
    recipes = await recipes_for_products(db, products)
    return await plan_engine.job_recipe_index(db, recipes, jobs)


async def parts_of(db, product: Product) -> dict[str, int]:
    rows = (await db.execute(select(ProductPart).where(ProductPart.product_id == product.id))).scalars()
    return {row.name_key: row.id for row in rows}


async def test_job_on_current_bytes_uses_current_file(db_session):
    file = await a_file(db_session, [plate(1, "lid", "lid", "lid", "lid", "lid", "lid")])
    product = await a_product(db_session, "Box", file, [1], ["lid"])
    source = await a_source(db_session, CURRENT, [plate(1, "lid")])
    job = JobRef(file.id, 1, source.id)

    got = plan_engine.recipes_for_job(await index_for(db_session, [job]), job)

    lid = (await parts_of(db_session, product))["lid"]
    assert got.by_product[product.id].yield_by_part == {lid: 6}
    assert got.verified and not got.on_previous_version


async def test_job_on_previous_version_counts_its_own_parts(db_session):
    file = await a_file(db_session, [plate(1, *["lid"] * 6)])
    product = await a_product(db_session, "Box", file, [1], ["lid"])
    db_session.add(
        LibraryFileVersion(
            library_file_id=file.id,
            file_hash=OLD,
            file_size=1,
            file_metadata={"plates": [plate(1, *["lid"] * 4)]},
            plate_pairs={"1": 1},
            origin="upload",
        )
    )
    source = await a_source(db_session, OLD, [plate(1, *["lid"] * 4)])
    job = JobRef(file.id, 1, source.id)

    got = plan_engine.recipes_for_job(await index_for(db_session, [job]), job)

    lid = (await parts_of(db_session, product))["lid"]
    assert got.by_product[product.id].yield_by_part == {lid: 4}
    assert got.verified and got.on_previous_version


async def test_job_follows_plate_pair_to_its_product_plate(db_session):
    # The new version swapped the plates: the lids moved from plate 1 to plate 2.
    file = await a_file(db_session, [plate(1, "base"), plate(2, "lid", "lid")])
    lids = await a_product(db_session, "Lids", file, [2], ["lid"])
    bases = await a_product(db_session, "Bases", file, [1], ["base"])
    db_session.add(
        LibraryFileVersion(
            library_file_id=file.id,
            file_hash=OLD,
            file_size=1,
            file_metadata={"plates": [plate(1, "lid", "lid", "lid"), plate(2, "base")]},
            plate_pairs={"1": 2, "2": 1},
            origin="upload",
        )
    )
    source = await a_source(db_session, OLD, [plate(1, "lid", "lid", "lid"), plate(2, "base")])
    job = JobRef(file.id, 1, source.id)

    got = plan_engine.recipes_for_job(await index_for(db_session, [job]), job)

    lid = (await parts_of(db_session, lids))["lid"]
    assert set(got.by_product) == {lids.id}
    assert got.by_product[lids.id].yield_by_part == {lid: 3}
    assert bases.id not in got.by_product


async def test_job_two_versions_back_falls_back_to_same_index_unverified(db_session):
    file = await a_file(db_session, [plate(1, *["lid"] * 6)])
    product = await a_product(db_session, "Box", file, [1], ["lid"])
    db_session.add(
        LibraryFileVersion(
            library_file_id=file.id,
            file_hash=OLD,
            file_size=1,
            file_metadata={"plates": [plate(1, *["lid"] * 4)]},
            plate_pairs={"1": 1},
            origin="upload",
        )
    )
    source = await a_source(db_session, OLDER, [plate(1, *["lid"] * 2)])
    job = JobRef(file.id, 1, source.id)

    got = plan_engine.recipes_for_job(await index_for(db_session, [job]), job)

    lid = (await parts_of(db_session, product))["lid"]
    assert got.by_product[product.id].yield_by_part == {lid: 2}
    assert not got.verified and got.on_previous_version


async def test_job_on_an_unpaired_old_plate_counts_for_no_plate_of_the_product(db_session):
    file = await a_file(db_session, [plate(1, *["lid"] * 6)])
    product = await a_product(db_session, "Box", file, [1], ["lid"])
    db_session.add(
        LibraryFileVersion(
            library_file_id=file.id,
            file_hash=OLD,
            file_size=1,
            file_metadata={"plates": [plate(1, "lid"), plate(2, "knob")]},
            plate_pairs={"1": 1},
            origin="upload",
        )
    )
    source = await a_source(db_session, OLD, [plate(1, "lid"), plate(2, "knob")])
    job = JobRef(file.id, 2, source.id)

    got = plan_engine.recipes_for_job(await index_for(db_session, [job]), job)

    assert product.id not in got.by_product
    assert not got.verified


async def test_job_without_snapshot_metadata_uses_current_file_unverified(db_session):
    file = await a_file(db_session, [plate(1, *["lid"] * 6)])
    product = await a_product(db_session, "Box", file, [1], ["lid"])
    source = await a_source(db_session, OLD, None)
    job = JobRef(file.id, 1, source.id)

    got = plan_engine.recipes_for_job(await index_for(db_session, [job]), job)

    lid = (await parts_of(db_session, product))["lid"]
    assert got.by_product[product.id].yield_by_part == {lid: 6}
    assert not got.verified and got.on_previous_version


async def test_job_without_own_copy_prints_the_current_file(db_session):
    file = await a_file(db_session, [plate(1, *["lid"] * 6)])
    product = await a_product(db_session, "Box", file, [1], ["lid"])
    job = JobRef(file.id, 1, None)

    got = plan_engine.recipes_for_job(await index_for(db_session, [job]), job)

    lid = (await parts_of(db_session, product))["lid"]
    assert got.by_product[product.id].yield_by_part == {lid: 6}
    assert got.verified and not got.on_previous_version


async def test_whole_file_plate_reads_the_snapshot_whole(db_session):
    file = await a_file(db_session, [plate(1, *["lid"] * 6)])
    product = await a_product(db_session, "Box", file, [0], ["lid"])
    db_session.add(
        LibraryFileVersion(
            library_file_id=file.id,
            file_hash=OLD,
            file_size=1,
            file_metadata={"plates": [plate(1, *["lid"] * 4)]},
            plate_pairs={"1": 1},
            origin="upload",
        )
    )
    source = await a_source(db_session, OLD, [plate(1, *["lid"] * 4)])
    job = JobRef(file.id, 1, source.id)

    got = plan_engine.recipes_for_job(await index_for(db_session, [job]), job)

    lid = (await parts_of(db_session, product))["lid"]
    assert got.by_product[product.id].yield_by_part == {lid: 4}
