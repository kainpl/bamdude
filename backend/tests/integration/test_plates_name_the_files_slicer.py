"""The plates answer names the slicer that wrote the file's own settings, from both doors.

The Slice dialog offers a project's own process settings (#2622) from the
library's and the archive's plates answer alike. A value Bambu Studio and
OrcaSlicer read differently is sent only to the one that wrote it, so both
answers name it (`design_settings.file_slicer`), `null` when the file does not
say.
"""

import io
import zipfile
from pathlib import Path

import pytest

from backend.app.api.routes import library as library_routes
from backend.app.models.library import LibraryFile

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

# As OrcaSlicer 2.4+ writes the model's head (Bambu Studio's Application for compatibility, its own mark beside it).
ORCA = '<metadata name="Application">BambuStudio-02.08.01.55</metadata><metadata name="OrcaSlicer">2.5.4</metadata>'
STUDIO = '<metadata name="Application">BambuStudio-02.04.00.70</metadata>'

# ``places_kept_by``: who leaves the objects where the file puts them; another slicer places them itself (#3971).
CASES = [
    (ORCA, "orcaslicer", ["bambu_studio", "orcaslicer"]),
    (STUDIO, "bambu_studio", ["bambu_studio", "orcaslicer"]),
    ('<metadata name="Application">OrcaSlicer-2.5.4</metadata>', None, ["orcaslicer"]),
    ('<metadata name="Application">FreeCAD</metadata>', None, []),
    ("", None, []),
]


def _project(head: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("3D/3dmodel.model", f"<model>{head}<resources/></model>")
    return buffer.getvalue()


@pytest.mark.parametrize(("head", "slicer", "kept_by"), CASES)
async def test_the_library_answer_names_it(async_client, db_session, tmp_path, monkeypatch, head, slicer, kept_by):
    content = _project(head)
    monkeypatch.setattr(library_routes.app_settings, "base_dir", tmp_path)
    (tmp_path / "library").mkdir()
    (tmp_path / "library" / "cube.3mf").write_bytes(content)
    row = LibraryFile(filename="cube.3mf", file_path="library/cube.3mf", file_type="3mf", file_size=len(content))
    db_session.add(row)
    await db_session.commit()
    await db_session.refresh(row)

    response = await async_client.get(f"/api/v1/library/files/{row.id}/plates")

    assert response.status_code == 200, response.text
    assert response.json()["design_slicer"] == slicer
    assert response.json()["places_kept_by"] == kept_by


@pytest.mark.parametrize(("head", "slicer", "kept_by"), CASES)
async def test_the_archive_answer_names_it(
    async_client, archive_factory, printer_factory, tmp_path: Path, monkeypatch, head, slicer, kept_by
):
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "base_dir", tmp_path)
    (tmp_path / "cube.3mf").write_bytes(_project(head))
    printer = await printer_factory()
    archive = await archive_factory(printer.id, filename="cube.3mf", file_path="cube.3mf")

    response = await async_client.get(f"/api/v1/archives/{archive.id}/plates")

    assert response.status_code == 200, response.text
    assert response.json()["design_slicer"] == slicer
    assert response.json()["places_kept_by"] == kept_by
