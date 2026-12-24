"""m327: a vendor an import guessed from a preset's name leaves the preset, its mirror row and its family."""

import json

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.core.database import Base
from backend.app.migrations import m327_preset_vendor_guess as m327
from backend.app.models.local_preset import LocalPreset
from backend.app.models.user_filament import UserFilamentFamily, UserFilamentPreset

#: name -> (the column the old import wrote, the settings it stored, the vendor left after the upgrade)
PRESETS = {
    "A1 Mini Sunlu PETG": ("A1 Mini Sunlu", {}, None),
    "P1S Sunlu PETG": ("P1S Sunlu", {"filament_vendor": [""]}, None),
    "X2D PLA": ("(Undefined)", {"filament_vendor": ["(Undefined)"]}, None),
    "Farm PETG": ("Sunlu", {"filament_vendor": ["Sunlu"]}, "Sunlu"),
    "Cloud PETG": ("eSUN", {"filament_vendor": '"eSUN"'}, "eSUN"),
    "Old PLA": (None, {}, None),
}


async def check_the_guess_is_cleared(engine) -> None:
    """The one scenario, run on both databases."""
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as db:
        for number, (name, (vendor, setting, _)) in enumerate(PRESETS.items(), start=1):
            preset = LocalPreset(
                name=name,
                preset_type="filament",
                source="orcaslicer",
                filament_vendor=vendor,
                setting=json.dumps(setting),
            )
            db.add(preset)
            await db.flush()
            db.add(
                UserFilamentPreset(
                    ecosystem="orca",
                    source="local",
                    local_preset_id=preset.id,
                    name=name,
                    family_filament_id=f"P{number:07d}",
                    vendor=vendor,
                )
            )
            db.add(
                UserFilamentFamily(
                    filament_id=f"P{number:07d}", ecosystem="orca", alias=name, vendor=vendor, origin="local"
                )
            )
        # A cloud family that happens to be called the same is not the import's.
        db.add(
            UserFilamentFamily(
                filament_id="Pcloud01", ecosystem="bambu", alias="Mine", vendor="A1 Mini Sunlu", origin="cloud_bambu"
            )
        )
        db.add(
            UserFilamentFamily(
                filament_id="Pcloud02", ecosystem="orca", alias="Nobody's", vendor="(Undefined)", origin="cloud_orca"
            )
        )
        await db.commit()

    await m327.seed(sessions)
    await m327.seed(sessions)  # repeat-safe

    expected = {name: left for name, (_, _, left) in PRESETS.items()}
    async with sessions() as db:
        assert dict((await db.execute(select(LocalPreset.name, LocalPreset.filament_vendor))).all()) == expected
        assert dict((await db.execute(select(UserFilamentPreset.name, UserFilamentPreset.vendor))).all()) == expected
        families = dict((await db.execute(select(UserFilamentFamily.alias, UserFilamentFamily.vendor))).all())
        assert families == {**expected, "Mine": "A1 Mini Sunlu", "Nobody's": None}


async def test_only_a_guessed_vendor_is_cleared():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(
                Base.metadata.create_all,
                tables=[LocalPreset.__table__, UserFilamentPreset.__table__, UserFilamentFamily.__table__],
            )
        await check_the_guess_is_cleared(engine)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("setting", ["not json", "null", "[]"])
async def test_settings_that_cannot_be_read_stop_nothing(setting):
    engine = create_async_engine("sqlite+aiosqlite://")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(
                Base.metadata.create_all,
                tables=[LocalPreset.__table__, UserFilamentPreset.__table__, UserFilamentFamily.__table__],
            )
        async with sessions() as db:
            db.add(LocalPreset(name="Sunlu PLA", preset_type="filament", filament_vendor="Sunlu", setting=setting))
            await db.commit()
        await m327.seed(sessions)
        async with sessions() as db:
            assert (await db.execute(select(LocalPreset.filament_vendor))).scalar_one() == "Sunlu"
    finally:
        await engine.dispose()
