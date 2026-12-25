"""The post-print cleanup deletes the file the printer printed, never one named like the file a person gave."""

import pytest
from sqlalchemy import update

from backend.app.models.archive import PrintArchive
from backend.app.models.printer import Printer
from backend.tests.integration.test_post_print_cleanup_parks_held_files import (  # noqa: F401
    an_execution,
    finish,
    make_rig,
    rig,
)


@pytest.mark.asyncio
async def test_a_given_files_name_is_not_a_path_on_the_card(rig):  # noqa: F811
    archive_id, _ = await an_execution(rig, name="job")
    async with rig.db() as db:
        await db.execute(update(Printer).where(Printer.id == rig.printer_id).values(cleanup_after_print=True))
        archive = await db.get(PrintArchive, archive_id)
        archive.filename = "Lamp.gcode.3mf"
        extra = {k: v for k, v in (archive.extra_data or {}).items() if k != "dispatch_intent"}
        archive.extra_data = {**extra, "print_file_given": True}
        await db.commit()
    rig.card.put("/job.3mf")
    rig.card.put("/Lamp.3mf")

    await finish(rig)

    assert sorted(rig.card.files) == ["/Lamp.3mf"]
