"""«Send» goes to the library, end to end on a real database (#153), and the auto tier's plates.

A Send writes no queue row; the slicer's Print queues the very file it uploaded, with the command's
options. A multi-plate upload to the auto tier is one row per plate, each with its own filaments.
"""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.app.services.virtual_printer.manager import VirtualPrinterInstance
from backend.tests.fixtures.filament_routing_cases import write_routing_3mf
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401
from backend.tests.integration.test_filament_routing_dispatch import setup_source

pytestmark = pytest.mark.integration


def _vp(tmp_path, test_engine, mode, **kwargs):
    return VirtualPrinterInstance(
        vp_id=1,
        name="Synthetic",
        mode=mode,
        model="C11",
        access_code="00000000",
        serial_suffix="000000001",
        base_dir=tmp_path / "vp",
        session_factory=async_sessionmaker(test_engine, expire_on_commit=False),
        **kwargs,
    )


async def test_a_send_writes_no_row_and_the_slicers_print_queues_its_upload(
    db_session, test_engine, tmp_path, printer_factory, monkeypatch
):
    source, printer, queue, _ = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source.file_metadata = {"sliced_for_model": "P1P", "plates": [{"index": 15}]}
    await db_session.commit()
    vp = _vp(tmp_path, test_engine, "print_queue", target_printer_id=printer.id, send_to_library=True)
    monkeypatch.setattr(vp, "_save_to_library", AsyncMock(return_value=source))
    monkeypatch.setattr(vp, "_find_best_queue", AsyncMock(return_value=queue))
    path = Path(source.file_path)

    await vp.on_file_received(path, "127.0.0.1")
    assert (await db_session.execute(select(PrintQueueItem))).scalar_one_or_none() is None

    await vp.on_print_command("part", {"file": path.name, "timelapse": True, "bed_leveling": False})

    row = (await db_session.execute(select(PrintQueueItem))).scalar_one()
    assert row.library_file_id == source.id
    assert row.plate_id == 15
    assert row.timelapse is True
    assert row.bed_levelling is False


async def test_a_multi_plate_upload_is_one_auto_queue_row_per_plate(
    db_session, test_engine, tmp_path, printer_factory, monkeypatch
):
    source, _, _, _ = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    write_routing_3mf(
        Path(source.file_path),
        {
            1: [{"id": 1, "type": "PLA", "color": "#FF0000", "used_g": "1"}],
            2: [{"id": 2, "type": "PETG", "color": "#00FF00", "used_g": "1"}],
        },
        model="P1P",
    )
    source.file_metadata = {"sliced_for_model": "P1P", "plates": [{"index": 1}, {"index": 2}]}
    await db_session.commit()
    vp = _vp(tmp_path, test_engine, "auto_queue")
    monkeypatch.setattr(vp, "_save_to_library", AsyncMock(return_value=source))

    await vp._add_to_auto_queue(Path(source.file_path), "127.0.0.1")

    rows = (await db_session.execute(select(AutoQueueItem).order_by(AutoQueueItem.position))).scalars().all()
    assert [row.plate_id for row in rows] == [1, 2]
    assert [row.required_filament_types for row in rows] == ['["PLA"]', '["PETG"]']
    assert rows[1].position == rows[0].position + 1
    assert rows[0].queue_source_id == rows[1].queue_source_id
