"""A new file version keeps its products' plate identities and the part renames the operator agreed to.

Spec library-file-new-version r3, §2: before a version is committed, ``product_plates`` follow the plate pairs
(the ``ProductPlate.id`` stays, its ``plate_index`` moves), an agreed rename becomes an alias of the old part, and
a product whose parts changed without the operator's word is marked.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from backend.app.models.library import LibraryFile
from backend.app.models.product import Product, ProductOrigin, ProductPart, ProductPlate
from backend.app.services.library_versions import PairingDecision, apply_pairing
from backend.app.services.product_sync import sync_product_for_file

pytestmark = pytest.mark.integration


def meta(*plates: list[str]) -> dict:
    return {
        "plates": [
            {
                "index": i + 1,
                "printable_objects": {str(j + 1): name for j, name in enumerate(names)},
                "print_time_seconds": 60,
            }
            for i, names in enumerate(plates)
        ]
    }


async def a_linked_file(db, old_meta: dict, *, origin_plate_index: int | None = None):
    file = LibraryFile(
        filename="box.gcode.3mf",
        file_path="/x/box.gcode.3mf",
        file_hash="a" * 64,
        file_size=1,
        file_type="gcode",
        file_metadata=old_meta,
    )
    product = Product(name="Box")
    if origin_plate_index is not None:
        product.origin = ProductOrigin.ADHOC_PLATE.value
        product.origin_plate_index = origin_plate_index
    db.add_all([file, product])
    await db.flush()
    if origin_plate_index is not None:
        product.origin_file_id = file.id
    await sync_product_for_file(db, library_file_id=file.id, product_ids=[product.id])
    await db.commit()
    return file, product


async def new_version(db, file: LibraryFile, new_meta: dict) -> None:
    file.file_metadata = new_meta
    file.file_hash = "b" * 64
    await db.flush()


async def plates_of(db, product: Product) -> dict[int, int]:
    """``ProductPlate.id → plate_index``."""
    rows = (await db.execute(select(ProductPlate).where(ProductPlate.product_id == product.id))).scalars()
    return {plate.id: plate.plate_index for plate in rows}


async def parts_of(db, product: Product) -> dict[str, ProductPart]:
    rows = (await db.execute(select(ProductPart).where(ProductPart.product_id == product.id))).scalars()
    return {part.name_key: part for part in rows}


async def test_plate_ids_follow_pairs(db_session):
    old = meta(["lid", "lid"], ["base"])
    file, product = await a_linked_file(db_session, old)
    before = await plates_of(db_session, product)
    by_index = {index: plate_id for plate_id, index in before.items()}

    await new_version(db_session, file, meta(["rim"], ["lid", "lid"], ["base"]))
    await apply_pairing(db_session, file.id, old, PairingDecision(plate_pairs={1: 2, 2: 3}))
    await db_session.commit()

    after = await plates_of(db_session, product)
    # The same rows — a working-plan entry naming ``ProductPlate.id`` still names its plate.
    assert after[by_index[1]] == 2
    assert after[by_index[2]] == 3
    assert sorted(after.values()) == [1, 2, 3]


async def test_swapped_plates_do_not_violate_unique(db_session):
    old = meta(["lid", "lid"], ["base"])
    file, product = await a_linked_file(db_session, old)
    by_index = {index: plate_id for plate_id, index in (await plates_of(db_session, product)).items()}

    await new_version(db_session, file, meta(["base"], ["lid", "lid"]))
    await apply_pairing(db_session, file.id, old, PairingDecision(plate_pairs={1: 2, 2: 1}))
    await db_session.commit()

    after = await plates_of(db_session, product)
    assert after == {by_index[1]: 2, by_index[2]: 1}


async def test_accepted_rename_becomes_alias_of_old_part(db_session):
    old = meta(["lid", "lid", "lid", "lid"])
    file, product = await a_linked_file(db_session, old)
    lid = (await parts_of(db_session, product))["lid"]

    await new_version(db_session, file, meta(["lid_v2", "lid_v2", "lid_v2", "lid_v2"]))
    await apply_pairing(
        db_session, file.id, old, PairingDecision(plate_pairs={0: 0}, accepted_renames=[("lid", "lid_v2")])
    )
    await db_session.commit()

    parts = await parts_of(db_session, product)
    assert set(parts) == {"lid"}
    assert "lid_v2" in (parts["lid"].aliases or [])
    assert parts["lid"].id == lid.id
    assert (await db_session.get(Product, product.id)).version_notice is None


async def test_declined_rename_seeds_part_and_marks_product(db_session):
    old = meta(["lid", "lid", "lid", "lid"])
    file, product = await a_linked_file(db_session, old)

    await new_version(db_session, file, meta(["lid_v2", "lid_v2", "lid_v2", "lid_v2"]))
    await apply_pairing(db_session, file.id, old, PairingDecision(plate_pairs={0: 0}))
    await db_session.commit()

    parts = await parts_of(db_session, product)
    assert set(parts) == {"lid", "lid_v2"}
    notice = (await db_session.get(Product, product.id)).version_notice
    assert notice["kind"] == "parts_changed"
    assert notice["library_file_id"] == file.id


async def test_unpaired_old_plate_deleted_new_created(db_session):
    old = meta(["lid", "lid"], ["base"])
    file, product = await a_linked_file(db_session, old)
    by_index = {index: plate_id for plate_id, index in (await plates_of(db_session, product)).items()}
    # Another file's plate above them: SQLite hands a deleted row's id to the next insert otherwise.
    await a_linked_file(db_session, meta(["other"]))

    # Plate 2 ("base") is gone; a new plate 2 ("rim") is another plate, not the old one renumbered.
    await new_version(db_session, file, meta(["lid", "lid"], ["rim"]))
    await apply_pairing(db_session, file.id, old, PairingDecision(plate_pairs={1: 1}))
    await db_session.commit()

    after = await plates_of(db_session, product)
    assert after[by_index[1]] == 1
    assert by_index[2] not in after
    assert sorted(after.values()) == [1, 2]


async def test_unresolved_pairing_marks_product(db_session):
    old = meta(["lid", "lid"], ["knob"])
    file, product = await a_linked_file(db_session, old)

    await new_version(db_session, file, meta(["lid", "lid", "lid"], ["lid", "lid", "lid"], ["knob"]))
    await apply_pairing(db_session, file.id, old, PairingDecision(plate_pairs={2: 3}, unresolved=True))
    await db_session.commit()

    assert (await db_session.get(Product, product.id)).version_notice["kind"] == "pairing_needed"


async def test_adhoc_product_origin_index_follows_pair(db_session):
    old = meta(["lid", "lid"], ["base"])
    file, product = await a_linked_file(db_session, old, origin_plate_index=2)

    await new_version(db_session, file, meta(["base"], ["lid", "lid"]))
    await apply_pairing(db_session, file.id, old, PairingDecision(plate_pairs={1: 2, 2: 1}))
    await db_session.commit()

    assert (await db_session.get(Product, product.id)).origin_plate_index == 1
