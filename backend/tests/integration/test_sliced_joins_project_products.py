"""What is sliced of a project assembled here goes into the products that project is in (spec drukarmy-prepare §4)."""

from __future__ import annotations

import io
import zipfile

import pytest
from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes import library as library_routes
from backend.app.models.library import LibraryFile
from backend.app.models.product import Product, product_files, product_folders
from backend.app.services.library_identity import LibraryIdentity
from backend.app.services.slicer_api import SliceResult
from backend.tests.integration.order_shop import Shop, shop, storage  # noqa: F401
from backend.tests.integration.test_order_print_groups import only
from backend.tests.integration.test_slice_reports_the_whole_weight_3764 import _Request, sessions  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.usefixtures("sessions")]


def sliced_bytes(names: list[str], plate: int = 1) -> bytes:
    objects = "".join(f'<object identify_id="{n}" name="{name}" skipped="false"/>' for n, name in enumerate(names, 1))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(
            zipfile.ZipInfo("Metadata/slice_info.config"),  # no time of the clock: the same bytes every time
            f'<config><plate><metadata key="index" value="{plate}"/><metadata key="prediction" value="600"/>'
            f'<filament id="1" type="PLA" color="#FF0000" used_g="5"/>{objects}</plate></config>',
        )
        archive.writestr(zipfile.ZipInfo(f"Metadata/plate_{plate}.gcode"), f"; plate {plate}\n")
    return out.getvalue()


@pytest.fixture
def slices(shop: Shop, monkeypatch):  # noqa: F811
    return slicing(shop.db, monkeypatch)


def slicing(session: AsyncSession, monkeypatch):
    """Slice a library file; the slicer answers with these objects on the plate."""
    answer = {}

    async def slicer(db, **_how):
        return (
            SliceResult(
                content=answer["content"], print_time_seconds=600, filament_used_g=5.0, filament_used_mm=1600.0
            ),
            False,
        )

    async def no_preview(db, content, **_how):
        return content

    monkeypatch.setattr(library_routes, "_run_slicer_with_fallback", slicer)
    monkeypatch.setattr(library_routes, "sliced_preview", no_preview)

    async def run(file: LibraryFile, objects: list[str], *, by=None, before=None):
        answer["content"] = sliced_bytes(objects)
        proof = LibraryIdentity.capture(file)
        if before is not None:
            await before()
        await session.commit()
        async with AsyncSession(session.bind, expire_on_commit=False) as db:
            return await library_routes.slice_and_persist(
                db,
                model_bytes=b"model",
                model_filename=file.filename,
                folder_id=file.folder_id,
                extra_metadata={"sliced_from_library_file_id": file.id},
                request=_Request(),
                current_user_id=by and by.id,
                source_proof=proof,
            )

    return run


async def in_products(shop: Shop, file_id: int) -> set[int]:  # noqa: F811
    async with AsyncSession(shop.db.bind) as db:
        return set(
            await db.scalars(select(product_files.c.product_id).where(product_files.c.library_file_id == file_id))
        )


async def join(shop: Shop, file: LibraryFile, product: Product | None = None) -> None:  # noqa: F811
    from backend.app.services.product_sync import join_products

    await join_products(shop.db, file.id, [(product or shop.product).id])
    await shop.db.commit()


async def another(shop: Shop, name: str = "Інший") -> Product:  # noqa: F811
    product = Product(name=name)
    shop.db.add(product)
    await shop.db.commit()
    return product


async def test_a_sliced_project_joins_its_products(shop: Shop, slices):  # noqa: F811
    await shop.model("body.stl"), await shop.model("lid.stl")
    project = await shop.assembled({"body.stl": 1, "lid.stl": 1})
    await join(shop, project)
    said = await slices(project, ["body.stl", "lid.stl"])
    assert await in_products(shop, said.library_file_id) == {shop.product.id} and said.not_joined is False
    group = await only(shop)
    assert (group.state, group.plates[0].library_file_id) == ("sliced", said.library_file_id)
    assert await shop.parts() == ["body", "lid"], "no part is made of what the product knows"


async def test_it_keeps_the_folders_products_as_well(shop: Shop, slices):  # noqa: F811
    other, folder = await another(shop), await shop.folder("тека")
    await shop.db.execute(insert(product_folders).values(product_id=other.id, library_folder_id=folder.id))
    project = await shop.assembled({"body.stl": 1}, folder=folder)
    await join(shop, project)
    said = await slices(project, ["body.stl"])
    assert await in_products(shop, said.library_file_id) == {shop.product.id, other.id}


async def test_the_same_settings_again_join_ones_own_file(shop: Shop, slices):  # noqa: F811
    maker, other = await shop.person("maker", "admin"), await another(shop)
    first, second = await shop.assembled({"body.stl": 1}), await shop.assembled({"body.stl": 1})
    await join(shop, first)
    await join(shop, second, other)
    made = await slices(first, ["body.stl"], by=maker)
    again = await slices(second, ["body.stl"], by=maker)
    assert again.library_file_id == made.library_file_id and again.not_joined is False
    assert await in_products(shop, made.library_file_id) == {shop.product.id, other.id}


async def test_somebody_elses_file_is_left_alone_and_said(shop: Shop, slices):  # noqa: F811
    maker, colleague, other = (
        await shop.person("maker", "admin"),
        await shop.person("colleague", "admin"),
        await another(shop),
    )
    first, second = await shop.assembled({"body.stl": 1}), await shop.assembled({"body.stl": 1})
    await join(shop, first)
    await join(shop, second, other)
    made = await slices(first, ["body.stl"], by=colleague)
    again = await slices(second, ["body.stl"], by=maker)
    assert (again.library_file_id, again.not_joined) == (made.library_file_id, True)
    assert await in_products(shop, made.library_file_id) == {shop.product.id}


async def test_somebody_elses_that_is_in_them_already_says_nothing(shop: Shop, slices):  # noqa: F811
    maker, colleague = await shop.person("maker", "admin"), await shop.person("colleague", "admin")
    project = await shop.assembled({"body.stl": 1})
    await join(shop, project)
    made = await slices(project, ["body.stl"], by=colleague)
    again = await slices(project, ["body.stl"], by=maker)
    assert (again.library_file_id, again.not_joined) == (made.library_file_id, False)


async def test_a_project_not_assembled_here_changes_nothing(shop: Shop, slices):  # noqa: F811
    project = await shop.linked_file("studio.3mf", "3mf", file_metadata={"plates": []})
    said = await slices(project, ["body.stl"])
    assert await in_products(shop, said.library_file_id) == set() and said.not_joined is False


async def test_the_project_left_the_product_while_it_was_sliced(shop: Shop, slices):  # noqa: F811
    project = await shop.assembled({"body.stl": 1})
    await join(shop, project)

    async def left():
        await shop.db.execute(delete(product_files).where(product_files.c.library_file_id == project.id))

    said = await slices(project, ["body.stl"], before=left)
    assert await in_products(shop, said.library_file_id) == set() and said.not_joined is False
