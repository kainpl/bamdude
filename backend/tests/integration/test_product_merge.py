"""What becomes of everything two products have when they become one (spec workshop-product-merge).

The merge itself is asked here, without its door (``test_product_merge_api.py`` has that one). What it should
come to is worked out by the plan, which its own tests judge; here it is read back from the database. The same
tests run on PostgreSQL (``test_product_merge_postgres.py``).
"""

from __future__ import annotations

import errno
import os
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from backend.app.api.routes._workshop_rights import WorkshopView
from backend.app.core.database import Base
from backend.app.models.library import LibraryFolder
from backend.app.models.product import (
    Product,
    ProductFacet,
    ProductPart,
    ProductPlate,
    ProductSku,
    product_files,
    product_folders,
)
from backend.app.models.product_variant import ProductVariantGroup, ProductVariantOption
from backend.app.schemas.product_merge import MergeAnswers, MergePreview
from backend.app.services import part_images, product_facets, product_merge, product_skus, product_variants
from backend.app.services.product_files import product_attachments_dir, product_part_images_dir
from backend.app.services.product_merge_plan import Side, plan
from backend.tests.integration.test_drukarmy_known_product import part
from backend.tests.integration.test_product_attachments_api import PNG, _media_token
from backend.tests.integration.test_product_merge_api import everything, library_file
from backend.tests.unit.test_product_merge_plan import after

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def product(db, name: str, **card) -> Product:
    made = Product(name=name, **{"status": "ready", **card})
    db.add(made)
    await db.flush()
    return made


async def side(db, product_id: int) -> Side:
    return (await product_merge.sides(db, product_id, product_id))[0].side


async def anything(_right) -> None:
    """A person with every right."""


async def merge(db, first: int, second: int, seen: str | None = None, **answers) -> Product:
    said = MergeAnswers.model_validate(answers)
    seen = seen or product_merge.revision(*await product_merge.sides(db, first, second), said)
    return await product_merge.merge(db, first, second, said, seen, actor=None, view=WorkshopView(), ask=anything)


async def preview(db, first: int, second: int, **answers) -> MergePreview:
    async def may(_right) -> bool:
        return True

    said = MergeAnswers.model_validate(answers)
    return await product_merge.preview(db, first, second, said, WorkshopView(), may)


async def broken(db) -> list[str]:
    """Every row that names a row of another table that is not there. SQLite keeps no foreign key."""
    found = []
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            for key in column.foreign_keys:
                target = key.column
                lost = select(func.count()).where(column.is_not(None), column.not_in(select(target)))
                if count := await db.scalar(lost.select_from(table)):
                    found.append(f"{table.name}.{column.name}: {count}")
    return found


async def pair(db) -> tuple[Product, Product, dict[str, int]]:
    """Two products nobody has ordered: two groups in each, one of them in both; a file both have."""
    first, second = await product(db, "Перший"), await product(db, "Другий", status="draft")
    kind = await product_variants.create_group(db, first.id, "Тип", ["А", "Б"])
    grams = await product_variants.create_group(db, first.id, "Вага", ["600"], requires_part=True)
    their_grams = await product_variants.create_group(db, second.id, "Вага", ["600", "1000"], default_index=1)
    color = await product_variants.create_group(db, second.id, "Колір", ["білий", "чорний"], default_index=1)
    ids = {
        "a": kind.options[0].id,
        "b": kind.options[1].id,
        "600": grams.options[0].id,
        "their600": their_grams.options[0].id,
        "1000": their_grams.options[1].id,
        "white": color.options[0].id,
        "black": color.options[1].id,
        "kind": kind.id,
        "grams": grams.id,
        "their_grams": their_grams.id,
        "color": color.id,
    }
    for name, of, options, more in (
        ("bottom.stl", first, [ids["a"]], {}),
        ("lid.stl", first, [], {"extra_percent": 5}),
        ("flask_600.stl", first, [ids["600"]], {}),
        ("3388267_lid.stl", second, [], {"unit_price": 3.5, "remarks": "щільно", "print_params": {"walls": 4}}),
        ("flask_1000.stl", second, [ids["1000"]], {}),
        ("sticker.stl", second, [ids["white"], ids["black"]], {"sort_order": 1}),
    ):
        ids[f"{of.name[0]}:{name}"] = (await part(db, of, name, options, **more)).id
    sticker = await db.get(ProductPart, ids["Д:sticker.stl"])
    await product_variants.set_part_options(
        db, sticker, [ids["white"], ids["black"]], {ids["white"]: 2, ids["black"]: 3}
    )
    await product_skus.create(db, first.id, "F-A", [ids["a"]])
    await product_skus.set_base(db, second, "S")
    await product_skus.create(db, second.id, "S-1000", [ids["1000"]])
    await product_skus.create(db, second.id, "S-1000-W", [ids["1000"], ids["white"]])
    await db.commit()
    return first, second, ids


# --- the parts, the variants, the files ------------------------------------------------


async def test_two_products_become_one(db_session):
    db = db_session
    first, second, ids = await pair(db)
    both = await library_file(db, "both.gcode.3mf", [{"lid.stl": 1}, {"3388267_lid.stl": 2}], first.id, second.id)
    own = await library_file(
        db, "own.gcode.3mf", [{"flask_1000.stl": 1, "чуже": 3}, {"sticker.stl": 5}], second.id, sliced_for_model="X1C"
    )
    folders = [LibraryFolder(name=name) for name in ("спільна", "своя")]
    db.add_all(folders)
    await db.flush()
    for folder, of in ((folders[0], first), (folders[0], second), (folders[1], second)):
        await db.execute(product_folders.insert().values(product_id=of.id, library_folder_id=folder.id))
    await db.commit()

    answers = {"standing": {ids["kind"]: {"to": ids["b"]}}, "first_as": {ids["color"]: {"name": "без"}}}
    was = await side(db, first.id), await side(db, second.id)
    done = plan(*was, MergeAnswers.model_validate(answers))
    assert done.map is not None and done.problems == () and done.refusals == ()
    identity = {part.id: part.composition_identity for part in await db.scalars(select(ProductPart))}
    plates = {
        (plate.library_file_id, plate.plate_index): plate.id
        for of in (second.id, first.id)  # the first's twin is the one that stays
        for plate in await db.scalars(select(ProductPlate).where(ProductPlate.product_id == of))
    }

    kept = await merge(db, first.id, second.id, **answers)
    assert kept.id == first.id and await db.get(Product, second.id) is None
    assert await broken(db) == []

    now = await side(db, first.id)
    assert (now.name, now.catalogue) == ("Перший", True)
    # The groups: the first's, then the one that came, with their own numbers and options in order.
    assert [(g.id, g.name) for g in now.groups] == [
        (ids["kind"], "Тип"),
        (ids["grams"], "Вага"),
        (ids["color"], "Колір"),
    ]
    options = {group.id: dict(group.options) for group in now.groups}
    none = next(option for option, name in options[ids["color"]].items() if name == "без")
    made = {move.id: none for move in done.options if move.id < 0}
    done = done.numbered(made)
    assert options[ids["grams"]] == {ids["600"]: "600", ids["1000"]: "1000"}
    assert options[ids["color"]] == {none: "без", ids["white"]: "білий", ids["black"]: "чорний"}
    assert [g.default for g in now.groups] == [ids["a"], ids["600"], none]
    assert [g.id for g in now.groups if g.strict] == [group for group in (ids["grams"],) if group not in done.unmarked]

    # The parts are what the plan says; those that moved kept their numbers and identities.
    wanted = after(done, *was)
    assert [replace(p, aliases=(), sort_order=0, sliced=False) for p in now.parts] == [
        replace(wanted[p.id], aliases=(), sort_order=0, sliced=False) for p in now.parts
    ]
    names = [p.name for p in now.parts]
    assert sorted(names[:3]) == ["bottom.stl", "flask_600.stl", "lid.stl"] and set(names[3:]) == {
        "flask_1000.stl",
        "sticker.stl",
    }
    assert {part.id: part.composition_identity for part in await db.scalars(select(ProductPart))} == {
        p.id: identity[p.id] for p in now.parts
    }
    lid = await db.get(ProductPart, ids["П:lid.stl"], populate_existing=True)
    assert lid.aliases == ["lid.stl", "3388267_lid.stl"] and lid.name == "lid.stl"
    assert (lid.extra_percent, lid.unit_price, lid.remarks, lid.print_params) == (5, 3.5, "щільно", {"walls": 4})

    # The files: no link twice, one plate for the shared one, and nobody made parts of what lies on them.
    assert set((await db.execute(select(product_files))).tuples()) == {(first.id, both.id), (first.id, own.id)}
    assert set((await db.execute(select(product_folders))).tuples()) == {(first.id, f.id) for f in folders}
    assert {(p.library_file_id, p.plate_index): p.id for p in await db.scalars(select(ProductPlate))} == plates
    facets = set((await db.execute(select(ProductFacet))).scalars())
    assert {(facet.product_id, facet.kind, facet.value) for facet in facets} == {(first.id, "model", "X1C")}
    await product_facets.refresh(db, [first.id])
    assert {f.library_file_id for f in await db.scalars(select(ProductFacet))} == {own.id}

    rows = (await product_skus.load(db, [first.id]))[first.id]
    assert {(row.id, row.sku, row.options) for row in rows} == {
        *((row.id, row.sku, row.options) for row in was[0].skus),
        *((move.id, move.sku, move.options) for move in done.skus if move.options is not None),
    }
    assert {row.sku for row in rows} == {"F-A", "S", "S-1000", "S-1000-W"}
    assert all(row.groups == {o: g for g, of in options.items() for o in of if o in row.options} for row in rows)
    assert await db.scalar(select(func.count()).select_from(ProductSku)) == 4
    assert await db.scalar(select(func.count()).select_from(ProductVariantGroup)) == 3
    assert await db.scalar(select(func.count()).select_from(ProductVariantOption)) == 7


async def test_the_same_groups_and_a_sku_that_has_no_place(db_session):
    """Nothing is new: the second's rows go, the first's stay with their numbers. «1000» reads the first's own
    SKU here already, so the second's for it has no place either."""
    db = db_session
    first, second = await product(db, "Перший"), await product(db, "Другий")
    groups = [await product_variants.create_group(db, of.id, "Вага", ["600", "1000"]) for of in (first, second)]
    big = groups[1].options[1].id
    for of in (first, second):
        await part(db, of, "lid.stl")
    await product_skus.set_base(db, first, "F")
    await product_skus.create(db, second.id, "S-1000", [big])
    await product_skus.set_base(db, second, "S")
    await db.commit()
    await merge(db, first.id, second.id)
    assert await broken(db) == []
    now = await side(db, first.id)
    assert [(g.id, g.options) for g in now.groups] == [
        (groups[0].id, tuple((o.id, o.name) for o in groups[0].options)),
    ]
    assert [p.name for p in now.parts] == ["lid.stl"]
    assert [(row.sku, row.options) for row in now.skus] == [("F", frozenset())]
    assert await db.scalar(select(func.count()).select_from(ProductSku)) == 1


async def test_a_one_off_goes_into_a_catalogue_product(db_session):
    db = db_session
    first = await product(db, "Каталог")
    made = await library_file(db, "one.gcode.3mf", [{"lid.stl": 1}])
    second = await product(db, "one", origin="adhoc_plate", origin_file_id=made.id, origin_plate_index=0)
    await part(db, second, "lid.stl")
    await db.execute(product_files.insert().values(product_id=second.id, library_file_id=made.id))
    db.add(ProductPlate(product_id=second.id, library_file_id=made.id, plate_index=0))
    await db.commit()
    kept = await merge(db, first.id, second.id)
    assert (kept.origin, kept.origin_file_id) == ("catalog", None)
    assert [(p.product_id, p.library_file_id) for p in await db.scalars(select(ProductPlate))] == [(first.id, made.id)]
    assert [p.name for p in (await side(db, first.id)).parts] == ["lid.stl"]
    # The file can be a one-off again: nobody holds its plate.
    await product(db, "one", origin="adhoc_plate", origin_file_id=made.id, origin_plate_index=0)
    await db.commit()
    assert await broken(db) == []


# --- the card ---------------------------------------------------------------------------


async def test_the_firsts_card_stays_and_empty_fields_are_filled(db_session):
    db = db_session
    notice = {"kind": "parts_changed", "library_file_id": 1, "at": "2026-12-01T00:00:00"}
    first = await product(db, "Перший", designer="Я", version="2", is_active=False, license="", source_url=None)
    second = await product(
        db, "Другий", description="опис", designer="Хтось", version="1", license="CC-BY", design_id="77",
        source_url="https://example.com/m", status="draft", version_notice=notice,
    )  # fmt: skip
    await db.commit()
    kept = await merge(db, first.id, second.id)
    assert (kept.name, kept.status, kept.is_active, kept.designer, kept.version) == ("Перший", "ready", False, "Я", "2")
    assert (kept.description, kept.license, kept.design_id, kept.source_url, kept.version_notice) == (
        "опис",
        "CC-BY",
        "77",
        "https://example.com/m",
        notice,
    )
    assert kept.notes is None


@pytest.mark.parametrize("own", [None, "<p>своє</p>"])
async def test_notes_are_added_under_the_seconds_name(db_session, own):
    db = db_session
    first, second = await product(db, "Перший", notes=own), await product(db, "Д & <ругий>", notes="<p>клеїти</p>")
    await db.commit()
    kept = await merge(db, first.id, second.id)
    assert kept.notes == f"{own or ''}<p><strong>Д &amp; &lt;ругий&gt;</strong></p><p>клеїти</p>"


# --- pictures ----------------------------------------------------------------------------


def files_of(product_id: int) -> set[Path]:
    return {
        path
        for directory in (product_attachments_dir(product_id), product_part_images_dir(product_id))
        if directory.exists()
        for path in directory.iterdir()
    }


async def attached(client, product_id: int, name: str, category: str = "pictures") -> str:
    answer = await client.post(
        f"/api/v1/products/{product_id}/attachments",
        data={"category": category},
        files={"file": (name, PNG + name.encode(), "application/octet-stream")},
    )
    assert answer.status_code == 200, answer.text
    return answer.json()["filename"]


def photo(product_id: int, name: str) -> str:
    directory = product_part_images_dir(product_id)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name * 32}.png").write_bytes(PNG + name.encode())
    (directory / f"{name * 32}.sm.png").write_bytes(PNG + b"small" + name.encode())
    return f"{name * 32}.png"


@pytest.fixture
async def pictured(committing_client, db_session):
    """The second has three attachments, one without its file, a cover of its own and photos of its parts."""
    db = db_session
    first, second, ids = await pair(db)
    first_id, second_id = first.id, second.id
    own = await attached(committing_client, first.id, "bom.csv", "bom_docs")
    shots = [await attached(committing_client, second.id, name) for name in ("a.png", "b.png")]
    await attached(committing_client, second.id, "їхнє.csv", "bom_docs")
    (product_attachments_dir(second.id) / shots[1]).unlink()
    answer = await committing_client.put(
        f"/api/v1/products/{second.id}/cover-image", files={"file": ("c.png", PNG + b"cover", "image/png")}
    )
    assert answer.status_code == 200, answer.text
    for key, name in (("Д:flask_1000.stl", "a"), ("Д:3388267_lid.stl", "b"), ("Д:sticker.stl", "c")):
        values = {"image_source": "photo", "image_photo": photo(second.id, name)}
        await db.execute(update(ProductPart).where(ProductPart.id == ids[key]).values(**values))
    (product_part_images_dir(second.id) / f"{'c' * 32}.png").unlink()  # its file is gone
    await db.commit()
    db.expire_all()
    first, second = await db.get(Product, first_id), await db.get(Product, second_id)
    return committing_client, first, second, ids, own


def answers_of(ids: dict[str, int]) -> dict:
    return {"standing": {ids["kind"]: {"to": ids["b"]}}, "first_as": {ids["color"]: {"name": "без"}}}


async def test_pictures_follow(pictured, db_session):
    client, first, second, ids, own = pictured
    db, first_id, second_id = db_session, first.id, second.id
    before = files_of(second_id)
    kept = await merge(db, first_id, second_id, **answers_of(ids))
    await part_images.drain()

    listed = (await client.get(f"/api/v1/products/{first_id}/attachments")).json()
    assert [(a["category"], a["original_name"], a["sort_order"]) for a in listed] == [
        ("pictures", "a.png", 0),
        ("bom_docs", "bom.csv", 0),
        ("bom_docs", "їхнє.csv", 1),
    ]
    assert listed[1]["filename"] == own
    assert not {a["filename"] for a in listed} & {path.name for path in before}
    for one in listed:
        got = await client.get(f"/api/v1/products/{first_id}/attachments/{one['filename']}")
        assert got.status_code == 200 and got.content == PNG + one["original_name"].encode()

    token = await _media_token()
    cover = await client.get(f"/api/v1/products/{first_id}/cover-image?token={token}")
    assert cover.status_code == 200 and cover.content == PNG + b"cover"
    assert kept.cover_image_filename.startswith("cover_")

    flask = await db.get(ProductPart, ids["Д:flask_1000.stl"], populate_existing=True)
    sticker = await db.get(ProductPart, ids["Д:sticker.stl"], populate_existing=True)
    lid = await db.get(ProductPart, ids["П:lid.stl"], populate_existing=True)
    assert flask.image_source == "photo" and flask.image_photo != f"{'a' * 32}.png"
    path, _ = await part_images.image_file(db, flask.id, "lg")
    assert path.parent == product_part_images_dir(first_id) and path.read_bytes() == PNG + b"a"
    small, _ = await part_images.image_file(db, flask.id, "sm")
    assert small.read_bytes() == PNG + b"smalla"
    assert (sticker.image_source, sticker.image_photo) == ("auto", None)
    # The first's own lid had no picture chosen: the second's photo is its picture now.
    assert lid.image_source == "photo" and lid.image_photo != f"{'b' * 32}.png"
    theirs, _ = await part_images.image_file(db, lid.id, "lg")
    assert theirs.parent == product_part_images_dir(first_id) and theirs.read_bytes() == PNG + b"b"
    small_lid, _ = await part_images.image_file(db, lid.id, "sm")
    # Nothing of the second is left on the disk, and nothing in the first's folder is nobody's.
    assert files_of(second_id) == set()
    assert not product_attachments_dir(second_id).exists() and not product_part_images_dir(second_id).exists()
    named = {a["filename"] for a in listed} | {kept.cover_image_filename}
    named |= {one.name for one in (path, small, theirs, small_lid)}
    assert {path.name for path in files_of(first_id)} == named


async def test_a_cover_of_the_first_stays(pictured, db_session):
    client, first, second, ids, _ = pictured
    shown = await attached(client, first.id, "моє.png")
    kept = await merge(db_session, first.id, second.id, **answers_of(ids))
    await part_images.drain()
    assert kept.cover_image_filename is None
    assert [a["original_name"] for a in kept.attachments if a["category"] == "pictures"] == ["моє.png", "a.png"]
    assert next(a for a in kept.attachments if a["original_name"] == "моє.png")["filename"] == shown
    assert not [path for path in files_of(first.id) if path.name.startswith("cover_")]


async def test_a_cover_that_is_a_picture_of_the_gallery_is_the_same_picture(pictured, db_session):
    _, first, second, ids, _ = pictured
    picture = next(a["filename"] for a in second.attachments if a["original_name"] == "a.png")
    await db_session.execute(update(Product).where(Product.id == second.id).values(cover_image_filename=picture))
    await db_session.commit()
    kept = await merge(db_session, first.id, second.id, **answers_of(ids))
    (shot,) = (a["filename"] for a in kept.attachments if a["category"] == "pictures")
    assert kept.cover_image_filename == shot


def no_links(*_args, **_kwargs):
    raise OSError(errno.EPERM, "Operation not permitted")


@pytest.mark.parametrize("links", [True, False])
async def test_the_files_move_without_a_second_copy(pictured, db_session, monkeypatch, links):
    """The second's folder goes with it: what moves is the same file under its new name where the disk can."""
    _, first, second, ids, _ = pictured
    first_id, second_id = first.id, second.id
    theirs = {path.read_bytes(): path.stat() for path in files_of(second_id)}
    old = files_of(first_id)
    if not links:
        monkeypatch.setattr(os, "link", no_links)
    await merge(db_session, first_id, second_id, **answers_of(ids))
    await part_images.drain()
    moved = {path.read_bytes(): path.stat() for path in files_of(first_id) - old}
    assert moved and moved.keys() <= theirs.keys()
    assert {os.path.samestat(now, theirs[content]) for content, now in moved.items()} == {links}
    assert files_of(second_id) == set()


@pytest.mark.parametrize("what", ["attachment", "cover", "photo"])
async def test_a_file_that_cannot_be_copied_stops_the_merge(pictured, db_session, monkeypatch, what):
    """The originals go after the commit, so a copy that was not made would be the end of the file."""
    _, first, second, ids, _ = pictured
    db, first_id, second_id = db_session, first.id, second.id
    content = PNG + {"attachment": "їхнє.csv".encode(), "cover": b"cover", "photo": b"a"}[what]
    rows, files = await everything(db), files_of(first_id) | files_of(second_id)
    refused = []

    def full(copy):
        def copies(source, target, **kwargs):
            if Path(source).read_bytes() == content:
                refused.append(source)
                Path(target).write_bytes(content[:3])  # the part that fitted
                raise OSError(errno.ENOSPC, "No space left on device")
            return copy(source, target, **kwargs)

        return copies

    monkeypatch.setattr(os, "link", no_links)
    monkeypatch.setattr(shutil, "copy2", full(shutil.copy2))
    monkeypatch.setattr(shutil, "copyfile", full(shutil.copyfile))
    with pytest.raises(product_merge.MergeRefused) as no:
        await merge(db, first_id, second_id, **answers_of(ids))
    assert refused and (no.value.status, no.value.code) == (500, "merge_files")
    await db.rollback()
    await part_images.drain()
    assert files_of(first_id) | files_of(second_id) == files
    assert await everything(db) == rows


async def test_only_what_is_there_is_promised(pictured, db_session):
    _, first, second, ids, _ = pictured
    shown = await preview(db_session, first.id, second.id, **answers_of(ids))
    assert len(second.attachments) == 3 and shown.card.attachments == 2
    assert shown.card.missing == 2  # «b.png» and the photo of the sticker
    (lid,) = shown.pairs
    assert "picture" in lid.filled


@pytest.mark.parametrize("name", ["їхнє.csv", "a photo"])
async def test_a_file_that_went_since_is_told_again(pictured, db_session, name):
    """The disk the second's folder is on may go away between the preview and the press."""
    _, first, second, ids, _ = pictured
    first_id, second_id = first.id, second.id
    seen = await preview(db_session, first_id, second_id, **answers_of(ids))
    if name == "a photo":
        path = product_part_images_dir(second.id) / f"{'b' * 32}.png"
    else:
        row = next(a for a in second.attachments if a["original_name"] == name)
        path = product_attachments_dir(second.id) / row["filename"]
    path.unlink()
    with pytest.raises(product_merge.MergeRefused) as no:
        await merge(db_session, first_id, second_id, seen=seen.revision, **answers_of(ids))
    assert (no.value.status, no.value.code) == (409, "merge_changed")
    await db_session.rollback()
    shown = await preview(db_session, first_id, second_id, **answers_of(ids))
    (lid,) = shown.pairs
    assert shown.card.missing == 3 and ("picture" in lid.filled) == (name != "a photo")


async def test_a_failure_after_the_copy_leaves_both_as_they_were(pictured, db_session, monkeypatch):
    _, first, second, ids, _ = pictured
    db, first_id, second_id = db_session, first.id, second.id
    rows, files = await everything(db), files_of(first_id) | files_of(second_id)

    async def fails(*_args, **_kwargs):
        assert len(files_of(first_id)) > 1  # the copies are there
        raise RuntimeError("no")

    monkeypatch.setattr(product_merge.product_delete, "delete_product", fails)
    with pytest.raises(RuntimeError):
        await merge(db, first_id, second_id, **answers_of(ids))
    await db.rollback()
    await part_images.drain()
    assert files_of(first_id) | files_of(second_id) == files
    assert await everything(db) == rows


async def test_a_duplicate_still_copies_its_attachments(pictured):
    client, _, second, _, _ = pictured
    before = files_of(second.id)
    copy = (await client.post(f"/api/v1/products/{second.id}/duplicate", json={})).json()
    listed = (await client.get(f"/api/v1/products/{copy['id']}/attachments")).json()
    assert [(a["original_name"], a["sort_order"]) for a in listed] == [("a.png", 0), ("їхнє.csv", 0)]
    for one in listed:
        got = await client.get(f"/api/v1/products/{copy['id']}/attachments/{one['filename']}")
        assert got.content == PNG + one["original_name"].encode()
    cover = await client.get(f"/api/v1/products/{copy['id']}/cover-image?token={await _media_token()}")
    assert cover.content == PNG + b"cover"
    assert files_of(second.id) == before  # a copy, never a move
    assert {path.stat().st_nlink for path in before | files_of(copy["id"])} == {1}  # and a file of its own


async def test_what_a_pair_takes_and_what_is_lost(db_session):
    """An empty field of the first's part is filled and what both said differently goes; the preview names
    each. A price of 0 is a price, and a picture chosen by nobody is an empty field."""
    db = db_session
    first, second = await product(db, "Перший"), await product(db, "Другий")
    of_first = {
        "Гвинт": {"unit_price": 0.0, "sourcing_url": "https://a.test", "remarks": ""},
        "lid.stl": {"print_params": {"walls": 4, "source": 1}},
        "cup.stl": {"image_source": "photo", "image_photo": photo(first.id, "d"), "print_params": {"walls": 4}},
        "same.stl": {"unit_price": 2.0, "print_params": {"walls": 2, "source": 1}},
        "read.stl": {"print_params": {"walls": None, "source": 1}},  # read, and nothing was found
        "kept.stl": {"print_params": {"walls": 2}},
    }
    of_second = {
        "Гвинт": {"unit_price": 3.5, "sourcing_url": "https://b.test", "remarks": "М3"},
        "lid.stl": {"image_source": "photo", "image_photo": photo(second.id, "a"), "print_params": {"walls": 6}},
        "cup.stl": {"image_source": "photo", "image_photo": photo(second.id, "b"), "unit_price": 1.0},
        "same.stl": {"unit_price": 2.0, "print_params": {"walls": 2, "source": 7}},
        "read.stl": {"print_params": {"walls": 6, "source": 7}},
        "kept.stl": {"print_params": {"walls": None, "source": 7}},
        "own.stl": {"unit_price": 9.0},
    }
    ours = {}
    for of, parts in ((first, of_first), (second, of_second)):
        for name, more in parts.items():
            kind = {"kind": "purchased", "aliases": None} if name == "Гвинт" else {}
            made = await part(db, of, name, **kind)
            for field, value in more.items():
                setattr(made, field, value)
            if of is first:
                ours[name] = made.id
    await db.commit()
    first_id, second_id = first.id, second.id

    shown = await preview(db, first_id, second_id)
    assert [(one.part_id, one.part, one.filled, one.dropped) for one in shown.pairs] == [
        (ours["Гвинт"], "Гвинт", ["remarks"], ["unit_price", "sourcing_url"]),
        (ours["lid.stl"], "lid.stl", ["picture"], ["print_params"]),
        (ours["cup.stl"], "cup.stl", ["unit_price"], ["picture"]),
        (ours["read.stl"], "read.stl", ["print_params"], []),
    ]
    await merge(db, first_id, second_id)
    await part_images.drain()
    now = {name: await db.get(ProductPart, id, populate_existing=True) for name, id in ours.items()}
    screw, lid, cup = now["Гвинт"], now["lid.stl"], now["cup.stl"]
    assert (screw.unit_price, screw.sourcing_url, screw.remarks) == (0.0, "https://a.test", "М3")
    assert lid.print_params == {"walls": 4, "source": 1} and lid.image_source == "photo"
    assert cup.unit_price == 1.0 and cup.image_photo == f"{'d' * 32}.png"
    assert now["same.stl"].print_params == {"walls": 2, "source": 1}
    assert now["read.stl"].print_params == {"walls": 6, "source": 7}
    assert now["kept.stl"].print_params == {"walls": 2}


@pytest.mark.parametrize("ours", [None, 1, 2])
async def test_a_pinned_picture_goes_with_its_file(db_session, ours):
    """The second's part shows an object a person picked on a plate; the first's lid had no picture chosen, or
    the same object, or another one."""
    db = db_session
    first, second = await product(db, "Перший"), await product(db, "Другий")
    lid, theirs = await part(db, first, "lid.stl"), await part(db, second, "lid.stl")
    file = await library_file(db, "a.gcode.3mf", [{"lid.stl": 1}], second.id)
    pin = (file.id, 1, 1)
    for one, at in ((theirs, 1), (lid, ours)):
        if at is not None:
            one.image_source, one.image_file_id, one.image_plate_index, one.image_identify_id = (
                "instance",
                file.id,
                1,
                at,
            )
    await db.commit()
    lid_id = lid.id
    said = [(one.filled, one.dropped) for one in (await preview(db, first.id, second.id)).pairs]
    assert said == {None: [(["picture"], [])], 1: [], 2: [([], ["picture"])]}[ours]
    await merge(db, first.id, second.id)
    lid = await db.get(ProductPart, lid_id, populate_existing=True)
    assert lid.image_source == "instance"
    assert (lid.image_file_id, lid.image_plate_index, lid.image_identify_id) == (*pin[:2], ours or 1)
