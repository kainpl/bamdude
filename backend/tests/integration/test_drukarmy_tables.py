"""What deleting a Workshop or library thing does to DrukArmy's rows (spec drukarmy-orders, §3, §12).

A take is still taken at DrukArmy when its order, line, product or person goes here, so the row
stays and only loses the link. SQLite runs no foreign key action and may hand the number out
again, so every door that deletes one of these clears the link itself. The same tests run on
PostgreSQL (``test_drukarmy_tables_postgres.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.core.config import settings
from backend.app.models.drukarmy import (
    DrukArmyFileCopy,
    DrukArmyFolder,
    DrukArmyProduct,
    DrukArmyProductFile,
    DrukArmySettings,
    DrukArmyTake,
    DrukArmyVariant,
)
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.line_config import ProjectLineChoice
from backend.app.models.product import Product, ProductPart
from backend.app.models.product_variant import ProductVariantGroup, ProductVariantOption
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.services import product_variants

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

MADE = datetime(2026, 12, 1, 10, 0)


@dataclass(frozen=True)
class Taken:
    """One request taken: what the Workshop and the library hold of it, and DrukArmy's rows, by number."""

    user: int
    project: int
    line: int
    product: int
    body: int
    clip: int
    group: int
    plain: int
    angled: int
    root: int
    folder: int
    sub: int
    library_file: int
    path: Path
    da_product: int
    da_plain: int
    da_angled: int
    da_body: int
    da_clip: int
    da_copy: int
    take: int


@pytest.fixture
async def taken(db_session) -> Taken:
    db = db_session
    user = User(username="maker")
    product = Product(name="Tail fin")
    db.add_all([user, product])
    await db.flush()
    group = ProductVariantGroup(product_id=product.id, name="Variant")
    group.options = [ProductVariantOption(name="Plain", position=0), ProductVariantOption(name="Angled", position=1)]
    body = ProductPart(product_id=product.id, kind="printed", name="body", name_key="body.stl", qty_per_unit=1)
    clip = ProductPart(product_id=product.id, kind="printed", name="clip", name_key="clip.stl", qty_per_unit=2)
    root = LibraryFolder(name="PrintArmy", created_by_id=user.id)
    db.add_all([group, body, clip, root])
    await db.flush()
    plain, angled = group.options
    group.default_option_id = plain.id
    folder = LibraryFolder(name="DA-7 Tail fin", parent_id=root.id, created_by_id=user.id)
    db.add(folder)
    await db.flush()
    sub = LibraryFolder(name="Angled", parent_id=folder.id, created_by_id=user.id)
    path = Path(settings.library_dir) / "files" / "drukarmy-body.stl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"solid body")
    file = LibraryFile(
        filename="body.stl",
        file_path=str(path.relative_to(settings.base_dir)),
        file_type="stl",
        file_size=10,
        folder_id=folder.id,
        created_by_id=user.id,
    )
    order = Project(name="Request 501", status="active")
    db.add_all([sub, file, order])
    await db.flush()
    line = ProjectLine(project_id=order.id, product_id=product.id, quantity=5, mode="product", sort_order=0)
    db.add(line)
    await db.flush()
    # Straight into the table: ``seed_line`` asks for a sliced file, and nothing is sliced yet.
    db.add(ProjectLineChoice(line_id=line.id, group_id=group.id, option_id=plain.id))

    da = DrukArmyProduct(code="DA-7", product_id=product.id, group_id=group.id)
    db.add(da)
    await db.flush()
    da_plain = DrukArmyVariant(da_product_id=da.id, set_key="a" * 64, option_id=plain.id)
    da_angled = DrukArmyVariant(da_product_id=da.id, set_key="b" * 64, option_id=angled.id)
    da_body, da_clip = (
        DrukArmyProductFile(
            da_product_id=da.id,
            da_created_at=MADE,
            da_name=name,
            library_name=name,
            part_id=part.id,
            printable=True,
            counts={"a" * 64: count},
        )
        for name, part, count in (("body.stl", body, 1), ("clip.stl", clip, 2))
    )
    db.add_all([da_plain, da_angled, da_body, da_clip])
    await db.flush()
    copy = DrukArmyFileCopy(file_id=da_body.id, user_id=user.id, library_file_id=file.id, state="ready")
    take = DrukArmyTake(
        da_id=901,
        request_id=501,
        user_id=user.id,
        project_id=order.id,
        line_id=line.id,
        asked=5,
        reserved=5,
        da_variant_id=da_plain.id,
    )
    db.add_all(
        [
            copy,
            take,
            DrukArmySettings(user_id=user.id, folder_kind="picked", folder_id=root.id),
            DrukArmyFolder(root_folder_id=root.id, da_product_id=da.id, folder_id=folder.id),
            DrukArmyFolder(root_folder_id=root.id, da_product_id=da.id, da_variant_id=da_angled.id, folder_id=sub.id),
        ]
    )
    await db.commit()
    return Taken(
        user=user.id,
        project=order.id,
        line=line.id,
        product=product.id,
        body=body.id,
        clip=clip.id,
        group=group.id,
        plain=plain.id,
        angled=angled.id,
        root=root.id,
        folder=folder.id,
        sub=sub.id,
        library_file=file.id,
        path=path,
        da_product=da.id,
        da_plain=da_plain.id,
        da_angled=da_angled.id,
        da_body=da_body.id,
        da_clip=da_clip.id,
        da_copy=copy.id,
        take=take.id,
    )


async def _row(db, model, key):
    return await db.get(model, key, populate_existing=True)


async def _all(db, model):
    return (await db.scalars(select(model).order_by(*model.__table__.primary_key))).all()


async def test_only_one_open_take_per_person_and_request(db_session):
    maker, other = User(username="one"), User(username="two")
    db_session.add_all([maker, other])
    await db_session.flush()
    maker_id, other_id = maker.id, other.id
    db_session.add_all(
        [
            # Taken before: the same request may be taken again.
            DrukArmyTake(da_id=1, request_id=501, user_id=maker_id, asked=5),
            DrukArmyTake(da_id=2, request_id=501, user_id=maker_id, asked=5),
            DrukArmyTake(request_id=501, user_id=maker_id, asked=5),
            DrukArmyTake(request_id=502, user_id=maker_id, asked=5),
            DrukArmyTake(request_id=501, user_id=other_id, asked=5),
        ]
    )
    await db_session.commit()
    db_session.add(DrukArmyTake(request_id=501, user_id=maker_id, asked=7))
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()
    db_session.add(DrukArmyTake(da_id=2, request_id=777, user_id=maker_id, asked=1))
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


async def test_drukarmys_numbers_may_be_wider_than_ours(db_session):
    db_session.add(DrukArmyTake(da_id=2**40, request_id=2**40 + 1, asked=1))
    await db_session.commit()
    take = (await _all(db_session, DrukArmyTake))[0]
    assert (take.da_id, take.request_id) == (2**40, 2**40 + 1)


async def test_deleting_the_order_keeps_the_take(committing_client, db_session, taken):
    response = await committing_client.delete(f"/api/v1/projects/{taken.project}")
    assert response.status_code == 200, response.text
    take = await _row(db_session, DrukArmyTake, taken.take)
    assert (take.da_id, take.project_id, take.line_id) == (901, None, None)


async def test_deleting_the_line_keeps_the_order_and_the_take(committing_client, db_session, taken):
    response = await committing_client.delete(f"/api/v1/projects/{taken.project}/lines/{taken.line}")
    assert response.status_code == 200, response.text
    take = await _row(db_session, DrukArmyTake, taken.take)
    assert (take.da_id, take.project_id, take.line_id) == (901, taken.project, None)


async def test_deleting_the_product_only_breaks_the_links(committing_client, db_session, taken):
    assert (await committing_client.delete(f"/api/v1/projects/{taken.project}")).status_code == 200
    response = await committing_client.delete(f"/api/v1/products/{taken.product}")
    assert response.status_code == 200, response.text
    da = await _row(db_session, DrukArmyProduct, taken.da_product)
    assert (da.code, da.product_id, da.group_id) == ("DA-7", None, None)
    assert [v.option_id for v in await _all(db_session, DrukArmyVariant)] == [None, None]
    assert [(f.da_name, f.part_id) for f in await _all(db_session, DrukArmyProductFile)] == [
        ("body.stl", None),
        ("clip.stl", None),
    ]


async def test_deleting_a_part_only_breaks_its_link(committing_client, db_session, taken):
    response = await committing_client.delete(f"/api/v1/products/{taken.product}/parts/{taken.clip}")
    assert response.status_code == 200, response.text
    assert (await _row(db_session, DrukArmyProductFile, taken.da_clip)).part_id is None
    assert (await _row(db_session, DrukArmyProductFile, taken.da_body)).part_id == taken.body


async def test_a_merged_part_takes_the_files_over(committing_client, db_session, taken):
    response = await committing_client.post(
        f"/api/v1/products/{taken.product}/parts/{taken.body}/merge", json={"source_part_id": taken.clip}
    )
    assert response.status_code == 200, response.text
    assert (await _row(db_session, DrukArmyProductFile, taken.da_clip)).part_id == taken.body


async def test_deleting_an_option_only_breaks_its_link(committing_client, db_session, taken):
    response = await committing_client.delete(
        f"/api/v1/products/{taken.product}/variant-groups/{taken.group}/options/{taken.angled}"
    )
    assert response.status_code == 200, response.text
    assert (await _row(db_session, DrukArmyVariant, taken.da_angled)).option_id is None
    assert (await _row(db_session, DrukArmyVariant, taken.da_plain)).option_id == taken.plain
    assert (await _row(db_session, DrukArmyProduct, taken.da_product)).group_id == taken.group


async def test_deleting_the_group_breaks_its_own_link_and_its_options(committing_client, db_session, taken):
    assert (await committing_client.delete(f"/api/v1/projects/{taken.project}")).status_code == 200
    response = await committing_client.delete(f"/api/v1/products/{taken.product}/variant-groups/{taken.group}")
    assert response.status_code == 200, response.text
    da = await _row(db_session, DrukArmyProduct, taken.da_product)
    assert (da.product_id, da.group_id) == (taken.product, None)
    assert [v.option_id for v in await _all(db_session, DrukArmyVariant)] == [None, None]


async def _apply(client, db, taken, groups):
    revision = product_variants.revision(await product_variants.groups(db, taken.product))
    await db.rollback()
    return await client.put(f"/api/v1/products/{taken.product}/variants", json={"revision": revision, "groups": groups})


async def test_the_variants_manager_drops_options_and_groups_the_same_way(committing_client, db_session, taken):
    keep_plain = {
        "id": taken.group,
        "name": "Variant",
        "default": taken.plain,
        "options": [{"id": taken.plain, "name": "Plain"}],
    }
    response = await _apply(committing_client, db_session, taken, [keep_plain])
    assert response.status_code == 200, response.text
    assert (await _row(db_session, DrukArmyVariant, taken.da_angled)).option_id is None
    assert (await _row(db_session, DrukArmyVariant, taken.da_plain)).option_id == taken.plain

    assert (await committing_client.delete(f"/api/v1/projects/{taken.project}")).status_code == 200
    response = await _apply(committing_client, db_session, taken, [])
    assert response.status_code == 200, response.text
    assert (await _row(db_session, DrukArmyVariant, taken.da_plain)).option_id is None
    assert (await _row(db_session, DrukArmyProduct, taken.da_product)).group_id is None


async def test_the_library_trash_purge_is_a_deletion_too(committing_client, db_session, taken):
    response = await committing_client.delete(f"/api/v1/library/files/{taken.library_file}")
    assert response.status_code == 200, response.text
    copy = await _row(db_session, DrukArmyFileCopy, taken.da_copy)
    # In the trash: it may be brought back, so the copy is still this file.
    assert (copy.library_file_id, copy.state) == (taken.library_file, "ready")
    await db_session.rollback()

    response = await committing_client.delete(f"/api/v1/library/trash/{taken.library_file}")
    assert response.status_code == 200, response.text
    copy = await _row(db_session, DrukArmyFileCopy, taken.da_copy)
    assert (copy.library_file_id, copy.state, copy.error) == (None, "failed", "deleted")


async def test_deleting_the_products_folder_clears_the_place(committing_client, db_session, taken):
    response = await committing_client.delete(f"/api/v1/library/folders/{taken.folder}")
    assert response.status_code == 200, response.text
    # Its own row and the row of the variant folder inside it.
    assert await _all(db_session, DrukArmyFolder) == []
    setting = await _row(db_session, DrukArmySettings, taken.user)
    assert (setting.folder_kind, setting.folder_id) == ("picked", taken.root)


async def test_deleting_the_picked_folder_brings_the_person_back_to_their_own(committing_client, db_session, taken):
    response = await committing_client.delete(f"/api/v1/library/folders/{taken.root}")
    assert response.status_code == 200, response.text
    assert await _all(db_session, DrukArmyFolder) == []
    setting = await _row(db_session, DrukArmySettings, taken.user)
    assert (setting.folder_kind, setting.folder_id) == ("own", None)


async def test_deleting_a_user_removes_their_setting_and_copies_and_keeps_the_take(
    committing_client, db_session, taken
):
    response = await committing_client.delete(f"/api/v1/users/{taken.user}?delete_items=false")
    assert response.status_code == 204, response.text
    assert await _all(db_session, DrukArmySettings) == []
    assert await _all(db_session, DrukArmyFileCopy) == []
    take = await _row(db_session, DrukArmyTake, taken.take)
    assert (take.da_id, take.user_id, take.project_id) == (901, None, taken.project)
    # What DrukArmy says of the product belongs to nobody.
    assert (await _row(db_session, DrukArmyProductFile, taken.da_body)).part_id == taken.body


async def test_a_part_keeps_its_print_parameters(db_session, taken):
    part = await _row(db_session, ProductPart, taken.body)
    assert part.print_params is None
    part.print_params = {"infill": 30, "materials": ["PETG"]}
    await db_session.commit()
    assert (await _row(db_session, ProductPart, taken.body)).print_params == {"infill": 30, "materials": ["PETG"]}


async def test_the_migration_makes_what_a_fresh_install_has(db_session, test_engine, monkeypatch):
    """m331 to m342 on a database of the version before them, against ``create_all``: columns, uniqueness,
    indexes. What was there before each of them is there after it, and means the same."""
    from sqlalchemy import inspect
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from backend.app.migrations import (
        m331_drukarmy_takes as m331,
        m332_drukarmy_take_rated as m332,
        m333_drukarmy_progress as m333,
        m334_drukarmy_known_product as m334,
        m336_drukarmy_shipping as m336,
        m339_drukarmy_take_product as m339,
        m341_drukarmy_file_contents as m341,
        m342_drukarmy_quality as m342,
    )

    # The migration helpers ask the configured dialect, as in a running install.
    monkeypatch.setattr(settings, "database_url", test_engine.url.render_as_string(hide_password=False))
    tables = [
        "drukarmy_photos",
        "drukarmy_samples",
        "drukarmy_reports",
        "drukarmy_takes",
        "drukarmy_folders",
        "drukarmy_file_copies",
        "drukarmy_file_parts",
        "drukarmy_files",
        "drukarmy_variants",
        "drukarmy_products",
        "drukarmy_settings",
    ]

    def foreign_keys(sync, inspector, table):
        if sync.dialect.name == "sqlite":  # the inspector drops an inline key's ON DELETE
            rows = sync.exec_driver_sql(f"PRAGMA foreign_key_list({table})").all()
            return sorted((row[3], row[2], row[6]) for row in rows)
        return sorted(
            (f["constrained_columns"][0], f["referred_table"], f["options"].get("ondelete"))
            for f in inspector.get_foreign_keys(table)
        )

    def shape(sync):
        inspector = inspect(sync)
        found = {}
        for table in tables:
            found[table] = (
                {c["name"]: (str(c["type"]).split("(")[0], c["nullable"]) for c in inspector.get_columns(table)},
                sorted(tuple(u["column_names"]) for u in inspector.get_unique_constraints(table)),
                sorted(
                    (i["name"], tuple(i["column_names"]), bool(i["unique"]))
                    for i in inspector.get_indexes(table)
                    if not i.get("duplicates_constraint")
                ),
                foreign_keys(sync, inspector, table),
            )
        return found

    maker = User(username="before")
    orders = [Project(name=status, status=status) for status in ("active", "completed", "cancelled")]
    db_session.add_all([maker, *orders])
    await db_session.commit()
    async with test_engine.begin() as conn:
        fresh = await conn.run_sync(shape)
        for table in tables:
            await conn.exec_driver_sql(f"DROP TABLE {table}")
        await conn.exec_driver_sql("ALTER TABLE product_parts DROP COLUMN print_params")
        for _ in range(2):
            await m331.upgrade(conn)
            await m332.upgrade(conn)
        for statement in (
            "INSERT INTO drukarmy_takes (id, da_id, request_id, asked, reserved, agreed, rated, notes, created_at)"
            ' VALUES (5, 901, 501, 20, 18, 20, TRUE, \'[{"code": "file_changed", "file": "a.stl"},'
            ' {"code": "sku_taken"}]\', \'2026-12-28 10:00:00\')',
            "INSERT INTO drukarmy_products (id, code) VALUES (3, 'W1')",
            "INSERT INTO drukarmy_variants (id, da_product_id, set_key) VALUES (2, 3, '')",
            "INSERT INTO drukarmy_files (id, da_product_id, da_created_at, da_name, library_name, printable)"
            " VALUES (4, 3, '2026-12-01 10:00:00', 'a.stl', 'a.stl', TRUE)",
            "INSERT INTO drukarmy_file_copies (id, file_id, user_id, da_updated_at, state)"
            f" VALUES (6, 4, {maker.id}, '2026-12-02 10:00:00', 'ready')",
        ):
            await conn.exec_driver_sql(statement)
        for _ in range(2):
            await m333.upgrade(conn)
            await m334.upgrade(conn)
        for number, order in enumerate(orders, 21):
            await conn.exec_driver_sql(
                "INSERT INTO drukarmy_takes (id, da_id, request_id, project_id, asked, created_at)"
                f" VALUES ({number}, {number}, 501, {order.id}, 20, '2026-12-28 10:00:00')"
            )
        for _ in range(2):
            await m336.upgrade(conn)
            await m339.upgrade(conn)
            await m341.upgrade(conn)
            await m342.upgrade(conn)
        migrated = await conn.run_sync(shape)
        columns = await conn.run_sync(lambda sync: {c["name"] for c in inspect(sync).get_columns("product_parts")})
    for _ in range(2):
        await m333.seed(async_sessionmaker(test_engine, class_=AsyncSession))
        await m336.seed(async_sessionmaker(test_engine, class_=AsyncSession))
    take, copy = await _row(db_session, DrukArmyTake, 5), await _row(db_session, DrukArmyFileCopy, 6)
    assert (take.da_id, take.reserved, take.agreed, take.reports, take.archived) == (901, 18, 20, None, None)
    # An order closed before BamDude knew how to: its take is not moved now.
    assert [(await _row(db_session, DrukArmyTake, number)).closing for number in (5, 21, 22, 23)] == [
        None,
        None,
        "left",
        "left",
    ]
    made, variant = await _row(db_session, DrukArmyProduct, 3), await _row(db_session, DrukArmyVariant, 2)
    assert (made.adopted, variant.adopted) == (False, False)
    assert copy.newest_at == copy.da_updated_at == datetime(2026, 12, 2, 10, 0)
    assert take.notes == [{"code": "sku_taken"}]  # a changed file is marked beside its name now
    json_text = "JSON" if conn.dialect.name == "postgresql" else "TEXT"
    for table, (columns_of, *rest) in fresh.items():
        assert migrated[table][0] == {
            name: (json_text if kind == "JSON" else kind, nullable) for name, (kind, nullable) in columns_of.items()
        }, table
        assert list(migrated[table][1:]) == rest, table
    assert "print_params" in columns
