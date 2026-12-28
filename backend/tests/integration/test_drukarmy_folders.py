"""Where PrintArmy's files go: the person's setting, and the folder of a product and of its variant.

Spec drukarmy-orders §2: a folder is known by its number and not by its name, a subfolder has its
parent's owner and sharing, and nobody's files land in a folder a colleague keeps private.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.app.i18n import set_language_cache
from backend.app.models.drukarmy import DrukArmyFolder, DrukArmyProduct, DrukArmySettings, DrukArmyVariant
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.product import Product
from backend.app.models.user import User
from backend.app.schemas.drukarmy import DrukArmyText
from backend.app.services import drukarmy_folders as folders
from backend.app.services.library_folder_access import FolderActor
from backend.tests.integration.test_library_folder_ownership import OWN, _flat, _make_user

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

SETTINGS = "/api/v1/drukarmy/settings"
NAME = "W1 Корпус"


@pytest.fixture(autouse=True)
def ukrainian():
    set_language_cache("uk")
    yield
    set_language_cache("en")


@pytest.fixture
async def world(async_client, db_session):
    """Two people who see only what is theirs, and a product with one variant."""
    maker, maker_id = await _make_user(async_client, username="da_maker", permissions=[*OWN, "drukarmy:auth"])
    other, other_id = await _make_user(async_client, username="da_other", permissions=[*OWN, "drukarmy:auth"])
    product = Product(name="Корпус")
    db_session.add(product)
    await db_session.flush()
    da = DrukArmyProduct(code="W1", product_id=product.id)
    db_session.add(da)
    await db_session.flush()
    variant = DrukArmyVariant(da_product_id=da.id, set_key="a" * 64)
    db_session.add(variant)
    await db_session.commit()
    return SimpleNamespace(
        client=async_client,
        db=db_session,
        maker=FolderActor(await db_session.get(User, maker_id), False),
        other=FolderActor(await db_session.get(User, other_id), False),
        maker_auth=maker,
        other_auth=other,
        product=product,
        da=da,
        variant=variant,
    )


async def _choose(world, auth, status: int = 200, **choice) -> dict:
    resp = await world.client.put(SETTINGS, headers=auth, json=choice)
    assert resp.status_code == status, resp.text
    return resp.json()


async def _place(world, actor, *, variant: str | None = None) -> LibraryFolder:
    folder = await folders.place(
        world.db, actor, world.da, world.variant if variant else None, name=NAME, variant_name=variant
    )
    await world.db.commit()
    return folder


async def _reread(world) -> None:
    world.db.expire_all()
    for row in (world.maker.user, world.other.user, world.da, world.variant, world.product):
        await world.db.refresh(row)


def _shape(folder: LibraryFolder) -> tuple:
    return folder.name, folder.created_by_id, folder.shared, folder.is_external


async def _add(world, *rows) -> None:
    world.db.add_all(rows)
    await world.db.commit()


# --- whose folder it is ------------------------------------------------------------


async def test_a_private_root_has_private_subfolders(world):
    sub = await _place(world, world.maker, variant="600, чорний")
    product = await world.db.get(LibraryFolder, sub.parent_id)
    root = await world.db.get(LibraryFolder, product.parent_id)
    me = world.maker.user.id
    assert [_shape(f) for f in (root, product, sub)] == [
        ("ДрукАрмія", me, False, False),
        (NAME, me, False, False),
        ("600, чорний", me, False, False),
    ]
    assert root.parent_id is None


async def test_a_shared_root_has_shared_subfolders(world):
    await _choose(world, world.maker_auth, kind="shared")
    product = await _place(world, world.maker)
    root = await world.db.get(LibraryFolder, product.parent_id)
    assert [_shape(f) for f in (root, product)] == [
        ("ДрукАрмія", None, True, False),
        (NAME, None, True, False),
    ]


async def test_a_picked_folder_gives_its_owner_and_sharing(world):
    """The parent's, not the person's who took the request."""
    lent = LibraryFolder(name="Майстерня", created_by_id=world.other.user.id, shared=True)
    await _add(world, lent)
    await _choose(world, world.maker_auth, kind="picked", folder_id=lent.id)
    folder = await _place(world, world.maker)
    assert (folder.parent_id, folder.created_by_id, folder.shared) == (lent.id, world.other.user.id, True)


async def test_two_people_in_one_folder_share_one_subfolder(world):
    await _choose(world, world.maker_auth, kind="shared")
    await _choose(world, world.other_auth, kind="shared")
    first = await _place(world, world.maker, variant="600")
    assert (await _place(world, world.other, variant="600")).id == first.id
    assert (await _place(world, world.other)).id == first.parent_id


async def test_two_people_with_folders_of_their_own_have_two(world):
    first, second = await _place(world, world.maker), await _place(world, world.other)
    assert first.id != second.id
    assert (first.created_by_id, second.created_by_id) == (world.maker.user.id, world.other.user.id)


async def test_the_shared_choice_never_lands_in_somebodys_private_folder_of_that_name(world):
    private = LibraryFolder(name="ДрукАрмія", created_by_id=world.other.user.id)
    await _add(world, private)
    await _choose(world, world.maker_auth, kind="shared")
    folder = await _place(world, FolderActor(world.maker.user, True))  # even with a right to write anywhere
    assert folder.parent_id != private.id
    own = await _place(world, world.other)
    assert own.parent_id == private.id  # its owner's «own» one is the folder they have


@pytest.mark.parametrize("name", ["ДрукАрмія", "друкармія", "PrintArmy"])
async def test_a_folder_made_by_hand_is_the_root(world, name):
    mine = LibraryFolder(name=name, created_by_id=world.maker.user.id)
    share = LibraryFolder(name=name, is_external=True, external_path="/nas/da", shared=True)
    await _add(world, share, mine)
    assert (await _place(world, world.maker)).parent_id == mine.id
    await _choose(world, world.other_auth, kind="shared")
    assert (await _place(world, world.other)).parent_id != share.id  # a share is picked, never found


# --- the same folder again ------------------------------------------------------------


async def test_a_renamed_or_moved_folder_is_still_the_same(world):
    sub = await _place(world, world.maker, variant="600")
    product = await world.db.get(LibraryFolder, sub.parent_id)
    root = await world.db.get(LibraryFolder, product.parent_id)
    shelf = LibraryFolder(name="Полиця", created_by_id=world.maker.user.id)
    await _add(world, shelf)
    root.name, product.name, product.parent_id, sub.parent_id = "Запити", "Корпус малий", shelf.id, shelf.id
    await world.db.commit()
    assert (await _place(world, world.maker, variant="600")).id == sub.id
    assert (await _place(world, world.maker)).id == product.id


async def test_a_deleted_folder_is_made_again(world):
    sub = await _place(world, world.maker, variant="600")
    root_id = (await world.db.get(LibraryFolder, sub.parent_id)).parent_id
    resp = await world.client.delete(f"/api/v1/library/folders/{sub.parent_id}")
    assert resp.status_code == 200, resp.text
    await _reread(world)
    assert (await world.db.execute(select(DrukArmyFolder))).scalars().all() == []
    again = await _place(world, world.maker, variant="600")
    assert (await world.db.get(LibraryFolder, again.parent_id)).parent_id == root_id


async def test_a_deleted_shared_root_leaves_the_choice(world):
    await _choose(world, world.maker_auth, kind="shared")
    root_id = (await _place(world, world.maker)).parent_id
    assert (await world.client.delete(f"/api/v1/library/folders/{root_id}")).status_code == 200
    await _reread(world)
    assert (await world.client.get(SETTINGS, headers=world.maker_auth)).json()["kind"] == "shared"
    again = await _place(world, world.maker)
    assert (await world.db.get(LibraryFolder, again.parent_id)).shared is True


async def test_a_subfolder_closed_to_the_person_is_not_theirs_any_more(world):
    await _choose(world, world.maker_auth, kind="shared")
    first = await _place(world, world.maker)
    first.shared, first.created_by_id = False, world.other.user.id
    await world.db.commit()
    second = await _place(world, world.maker)
    assert second.id != first.id and second.shared is True
    assert (await _place(world, world.maker)).id == second.id


async def test_every_folder_made_is_linked_to_the_product(world):
    sub = await _place(world, world.maker, variant="600")
    root_id = (await world.db.get(LibraryFolder, sub.parent_id)).parent_id
    listed = _flat((await world.client.get("/api/v1/library/folders")).json())
    assert [p["id"] for p in listed[sub.id]["products"]] == [world.product.id]
    assert [p["id"] for p in listed[sub.parent_id]["products"]] == [world.product.id]
    assert listed[root_id]["products"] == []
    # The product was deleted here and made anew: the folder that stayed joins the new one.
    product = Product(name="Корпус")
    world.db.add(product)
    await world.db.flush()
    world.da.product_id = product.id
    await world.db.commit()
    assert (await _place(world, world.maker, variant="600")).id == sub.id
    listed = _flat((await world.client.get("/api/v1/library/folders")).json())
    assert product.id in [p["id"] for p in listed[sub.id]["products"]]


async def test_a_reader_of_own_files_does_not_see_a_colleagues_folder(world):
    sub = await _place(world, world.maker, variant="600")
    mine = _flat((await world.client.get("/api/v1/library/folders", headers=world.maker_auth)).json())
    theirs = _flat((await world.client.get("/api/v1/library/folders", headers=world.other_auth)).json())
    assert {sub.id, sub.parent_id} <= set(mine)
    assert not {sub.id, sub.parent_id} & set(theirs)


# --- a share -----------------------------------------------------------------------------


@pytest.fixture
async def share(world, tmp_path):
    folder = LibraryFolder(name="NAS", is_external=True, external_path=str(tmp_path), shared=True)
    await _add(world, folder)
    await _choose(world, world.maker_auth, kind="picked", folder_id=folder.id)
    return folder


async def test_a_share_gets_a_real_directory(world, share, tmp_path):
    sub = await _place(world, world.maker, variant="Магніт: так")
    product = await world.db.get(LibraryFolder, sub.parent_id)
    assert _shape(product) == (NAME, None, True, True)
    assert product.external_path == str(tmp_path / NAME)
    assert (tmp_path / NAME / "Магніт – так").is_dir()  # a colon is no name for a directory
    assert (await _place(world, world.maker, variant="Магніт: так")).id == sub.id


async def test_a_directory_already_on_the_share_is_taken(world, share, tmp_path):
    """Two makers may have made it before BamDude; a share has no second one of that name."""
    (tmp_path / NAME).mkdir()
    folder = await _place(world, world.maker)
    assert folder.external_path == str(tmp_path / NAME)
    scanned = LibraryFolder(
        name="600", parent_id=folder.id, is_external=True, external_path=str(tmp_path / NAME / "600"), shared=True
    )
    (tmp_path / NAME / "600").mkdir()
    await _add(world, scanned)
    assert (await _place(world, world.maker, variant="600")).id == scanned.id


# --- before DrukArmy is asked --------------------------------------------------------------


async def _refused(world, actor) -> None:
    with pytest.raises(HTTPException) as e:
        await folders.check(world.db, actor)
    assert (e.value.status_code, e.value.detail["error"]) == (409, "drukarmy_folder_unwritable")


async def test_a_picked_folder_that_became_unwritable_is_refused_before_drukarmy_is_asked(world):
    lent = LibraryFolder(name="Майстерня", created_by_id=world.other.user.id, shared=True)
    await _add(world, lent)
    await _choose(world, world.maker_auth, kind="picked", folder_id=lent.id)
    await folders.check(world.db, world.maker)
    lent.shared = False
    await world.db.commit()
    await _refused(world, world.maker)
    shown = (await world.client.get(SETTINGS, headers=world.maker_auth)).json()
    assert shown == {"kind": "picked", "folder_id": lent.id, "path": None}


async def test_a_share_that_went_away_or_read_only_is_refused(world, share, tmp_path):
    await folders.check(world.db, world.maker)
    share.external_readonly = True
    await world.db.commit()
    await _refused(world, world.maker)
    share.external_readonly, share.external_path = False, str(tmp_path / "gone")
    await world.db.commit()
    await _refused(world, world.maker)


async def test_looking_makes_nothing(world):
    await folders.check(world.db, world.maker)
    await world.client.get(SETTINGS, headers=world.maker_auth)
    assert (await world.db.execute(select(LibraryFolder))).scalars().all() == []
    assert (await world.db.execute(select(DrukArmySettings))).scalars().all() == []


# --- the setting -------------------------------------------------------------------------------


async def test_the_setting_is_the_persons_own(world):
    assert await _choose(world, world.maker_auth, kind="shared") == {
        "kind": "shared",
        "folder_id": None,
        "path": "ДрукАрмія",
    }
    theirs = await world.client.get(SETTINGS, headers=world.other_auth)
    assert theirs.json() == {"kind": "own", "folder_id": None, "path": "ДрукАрмія"}
    product = await _place(world, world.maker)
    assert (await world.client.get(SETTINGS, headers=world.maker_auth)).json()["folder_id"] == product.parent_id


async def test_a_picked_folder_is_shown_with_its_way(world):
    top = LibraryFolder(name="Моє", created_by_id=world.maker.user.id)
    await _add(world, top)
    low = LibraryFolder(name="Запити", parent_id=top.id, created_by_id=world.maker.user.id)
    await _add(world, low)
    assert await _choose(world, world.maker_auth, kind="picked", folder_id=low.id) == {
        "kind": "picked",
        "folder_id": low.id,
        "path": "Моє / Запити",
    }


async def test_what_cannot_be_picked(world, tmp_path):
    secret = LibraryFolder(name="чуже", created_by_id=world.other.user.id)
    readonly = LibraryFolder(
        name="NAS", is_external=True, external_readonly=True, external_path=str(tmp_path), shared=True
    )
    await _add(world, secret, readonly)
    await _choose(world, world.maker_auth, 422, kind="picked")
    await _choose(world, world.maker_auth, 422, kind="else")
    await _choose(world, world.maker_auth, 404, kind="picked", folder_id=secret.id)
    refused = await _choose(world, world.maker_auth, 409, kind="picked", folder_id=readonly.id)
    assert refused["detail"]["error"] == "drukarmy_folder_unwritable"


async def test_another_choice_moves_nothing(world):
    first = await _place(world, world.maker)
    world.db.add(
        LibraryFile(filename="a.stl", file_path="library/a.stl", file_type="stl", file_size=1, folder_id=first.id)
    )
    await world.db.commit()
    await _choose(world, world.maker_auth, kind="shared")
    second = await _place(world, world.maker)
    assert second.id != first.id
    assert await world.db.scalar(select(LibraryFile.folder_id)) == first.id
    await _choose(world, world.maker_auth, kind="own")
    assert (await _place(world, world.maker)).id == first.id


# --- names ------------------------------------------------------------------------------------------


async def test_the_name_of_a_folder():
    both = DrukArmyText(uk="Корпус", en="Case")
    assert folders.folder_name("W12345", both, "uk") == "W12345 Корпус"
    assert folders.folder_name("W12345", both, "en") == "W12345 Case"
    assert folders.folder_name("W12345", DrukArmyText(), "uk") == "W12345"
    assert folders.folder_name("W1", DrukArmyText(uk="a/b: c?"), "uk") == "W1 a-b – c-"
    assert len(folders.folder_name("W1", DrukArmyText(uk="Ї" * 300), "uk").encode()) <= 200


async def test_a_new_root_is_named_in_the_systems_language(world):
    set_language_cache("en")
    product = await _place(world, world.maker)
    assert (await world.db.get(LibraryFolder, product.parent_id)).name == "PrintArmy"
