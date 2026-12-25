"""Local (imported) filament presets are absorbed into the identity mirror
via their own CRUD path, not the cloud loop."""

import json

import pytest
from sqlalchemy import select

from backend.app.models.local_preset import LocalPreset
from backend.app.models.user_filament import UserFilamentFamily, UserFilamentPreset
from backend.app.services.filament_preset_sync import (
    absorb_all_local_presets,
    absorb_local_preset,
    drop_local_preset_row,
)
from backend.app.services.orca_profiles import import_orca_file


def _lp(name: str, setting: dict, preset_type: str = "filament") -> LocalPreset:
    return LocalPreset(
        name=name,
        preset_type=preset_type,
        source="orcaslicer",
        setting=json.dumps(setting),
        inherits=setting.get("inherits"),
    )


@pytest.mark.asyncio
async def test_absorbs_filament_with_own_filament_id(db_session):
    lp = _lp("My Custom @A1M", {"filament_id": "P4d64437", "inherits": ""})
    db_session.add(lp)
    await db_session.commit()
    await absorb_local_preset(db_session, lp)
    await db_session.commit()
    row = (await db_session.execute(select(UserFilamentPreset))).scalar_one()
    assert row.source == "local" and row.local_preset_id == lp.id
    assert row.family_filament_id == "P4d64437"


@pytest.mark.asyncio
async def test_absorbs_child_via_inherits_walk_and_skips_non_filament(db_session):
    child = _lp("Sunlu @A1M", {"inherits": "Generic PETG @BBL A1M"})
    process = _lp("0.2 Standard", {"inherits": "0.20mm Standard @BBL A1M"}, preset_type="process")
    db_session.add_all([child, process])
    await db_session.commit()
    count = await absorb_all_local_presets(db_session)
    await db_session.commit()
    assert count == 1
    row = (await db_session.execute(select(UserFilamentPreset))).scalar_one()
    assert row.family_filament_id == "GFG99"


@pytest.mark.asyncio
async def test_drop_removes_the_link_row(db_session):
    lp = _lp("Doomed", {"filament_id": "P0ddd000", "inherits": ""})
    db_session.add(lp)
    await db_session.commit()
    await absorb_local_preset(db_session, lp)
    await db_session.commit()
    await drop_local_preset_row(db_session, lp.id)
    await db_session.commit()
    assert (await db_session.execute(select(UserFilamentPreset))).scalars().first() is None


async def _import(db, name: str, **setting) -> LocalPreset:
    content = json.dumps({"name": name, "type": "filament", "filament_id": "P0feed00", **setting}).encode()
    assert (await import_orca_file("preset.json", content, db))["imported"] == 1
    return (await db.execute(select(LocalPreset).where(LocalPreset.name == name))).scalar_one()


async def _family_vendor(db) -> str | None:
    return (await db.execute(select(UserFilamentFamily.vendor))).scalar_one()


@pytest.mark.asyncio
@pytest.mark.parametrize("vendor", [None, [""], ["(Undefined)"]])
async def test_an_import_without_a_vendor_takes_none_from_the_name(db_session, vendor):
    setting = {} if vendor is None else {"filament_vendor": vendor}
    preset = await _import(db_session, "A1 Mini Sunlu PETG @Bambu Lab A1 mini", **setting)
    assert preset.filament_vendor is None
    assert preset.filament_type == "PETG"  # a material is a word of the name, no guess
    assert (await db_session.execute(select(UserFilamentPreset.vendor))).scalar_one() is None
    assert await _family_vendor(db_session) is None


@pytest.mark.asyncio
async def test_a_family_takes_the_vendor_once_a_preset_of_it_names_one(db_session):
    preset = await _import(db_session, "A1 Mini Sunlu PETG")
    preset.setting = json.dumps({**json.loads(preset.setting), "filament_vendor": ["Sunlu"]})
    await absorb_local_preset(db_session, preset)
    assert await _family_vendor(db_session) == "Sunlu"
    await _import(db_session, "Another PETG", filament_vendor=["eSUN"])
    assert await _family_vendor(db_session) == "Sunlu"  # a vendor it has stays
