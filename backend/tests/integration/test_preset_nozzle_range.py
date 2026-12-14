"""A spool's nozzle temperature range comes from its filament's presets (N27, upstream #3769 / #3768).

A spool stores a family; a family has one preset per printer and nozzle, and a range
stored on the spool replaces every printer's own on assignment. So a family answers a
range only when its presets agree, and the caller's own cloud mirrors count only for
the caller.
"""

import pytest
from httpx import AsyncClient

from backend.app.models.spool import Spool
from backend.app.models.user import User
from backend.app.models.user_filament import UserFilamentFamily, UserFilamentPreset
from backend.app.services.preset_nozzle_range import resolve_preset_nozzle_range

URL = "/api/v1/inventory/preset-nozzle-range"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a_system_family_whose_presets_agree_answers_its_range(async_client: AsyncClient):
    # Bambu PLA Basic states 190–240 °C on every printer and nozzle.
    resp = await async_client.get(URL, params={"slicer_filament": "GFA00"})
    assert resp.status_code == 200
    assert resp.json() == {"nozzle_temp_min": 190, "nozzle_temp_max": 240, "source": "system"}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a_family_whose_presets_disagree_answers_none(async_client: AsyncClient):
    # Bambu TPU 90A: 200–240 °C on most printers, 200–250 °C on others. One range on
    # the spool would replace each printer's own, so none is offered.
    resp = await async_client.get(URL, params={"slicer_filament": "GFU03"})
    assert resp.status_code == 200
    assert resp.json() == {"nozzle_temp_min": None, "nozzle_temp_max": None, "source": None}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_one_preset_answers_its_own_range(async_client: AsyncClient):
    # A legacy spool names one per-printer preset by its setting id: that preset's range.
    resp = await async_client.get(URL, params={"slicer_filament": "GFSU03_04"})
    assert resp.json() == {"nozzle_temp_min": 200, "nozzle_temp_max": 250, "source": "system"}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_unknown_filament_and_missing_parameter(async_client: AsyncClient):
    resp = await async_client.get(URL, params={"slicer_filament": "no-such-filament"})
    assert resp.status_code == 200
    assert resp.json()["nozzle_temp_min"] is None
    assert (await async_client.get(URL)).status_code == 422


async def _user(db, name: str) -> User:
    user = User(username=name, password_hash="x", role="user", is_active=True)
    db.add(user)
    await db.flush()
    return user


def _mirror(family: str, low: int | None, high: int | None, *, owner: int | None, source: str, n: int):
    return UserFilamentPreset(
        owner_user_id=owner,
        ecosystem="bambu",
        source=source,
        cloud_id=f"PFUS{family}{n}",
        name=f"Own PETG @BBL X1C #{n}",
        family_filament_id=family,
        nozzle_temp_min=low,
        nozzle_temp_max=high,
    )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a_users_family_counts_only_the_mirrors_the_caller_may_use(db_session):
    owner = await _user(db_session, "owner")
    other = await _user(db_session, "other")
    db_session.add(
        UserFilamentFamily(
            filament_id="P1a2b3c",
            ecosystem="bambu",
            alias="Own PETG",
            vendor="Own",
            filament_type="PETG",
            origin="cloud_bambu",
        )
    )
    db_session.add_all(
        [
            _mirror("P1a2b3c", 230, 260, owner=None, source="local", n=1),
            _mirror("P1a2b3c", 230, 260, owner=owner.id, source="cloud_bambu", n=2),
            # Another person's preset of the same family, with another range: not this caller's.
            _mirror("P1a2b3c", 240, 270, owner=other.id, source="cloud_bambu", n=3),
            # A preset that states no range does not take part.
            _mirror("P1a2b3c", None, None, owner=owner.id, source="cloud_bambu", n=4),
        ]
    )
    await db_session.commit()

    found = await resolve_preset_nozzle_range(db_session, "P1a2b3c", owner_user_id=owner.id)
    assert (found.min, found.max, found.source) == (230, 260, "cloud")

    shared_only = await resolve_preset_nozzle_range(db_session, "P1a2b3c", owner_user_id=None)
    assert (shared_only.min, shared_only.max, shared_only.source) == (230, 260, "local")

    # The other person sees their own preset beside the shared one: they disagree.
    assert await resolve_preset_nozzle_range(db_session, "P1a2b3c", owner_user_id=other.id) is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_an_edit_without_the_range_keeps_it(async_client: AsyncClient, db_session):
    # #3768: the dialog leaves the range out of an edit; the server keeps what is stored.
    spool = Spool(material="PLA", brand="Bambu Lab", rgba="FF0000FF", nozzle_temp_min=195, nozzle_temp_max=235)
    db_session.add(spool)
    await db_session.commit()
    await db_session.refresh(spool)

    resp = await async_client.patch(f"/api/v1/inventory/spools/{spool.id}", json={"note": "dry box 2"})
    assert resp.status_code == 200
    body = resp.json()
    assert (body["nozzle_temp_min"], body["nozzle_temp_max"]) == (195, 235)
