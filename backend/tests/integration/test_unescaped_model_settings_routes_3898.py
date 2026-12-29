"""The plates and the slice read a file the slicer wrote unescaped (upstream #3898).

Bambu Studio's CLI, given settings files, writes list values such as
``compatible_printers`` in ``model_settings.config`` with their own quotes
unescaped (BambuStudio#9699). Every file BamDude sliced carried that: the
plates lost their names, a re-slice of it failed in the CLI, and Bambu Studio
refused to open it. The plates read through the repair, the slice hands the
CLI a repaired file, and what it stores is repaired.
"""

import io
import json
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import defusedxml.ElementTree as ET
import pytest
from httpx import AsyncClient

MODEL_SETTINGS = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <object id="2">\n'
    '    <metadata key="name" value="Fensterbank.stl"/>\n'
    '    <metadata key="extruder" value="1"/>\n'
    '    <metadata key="compatible_printers" value=""Bambu Lab H3C 0.4 nozzle""/>\n'
    "  </object>\n  <plate>\n"
    '    <metadata key="plater_id" value="1"/>\n'
    '    <metadata key="plater_name" value="Logo Ver."/>\n'
    "    <model_instance>\n"
    '      <metadata key="object_id" value="2"/>\n'
    "    </model_instance>\n"
    "  </plate>\n</config>\n"
)
SLICE_INFO = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <plate>\n'
    '    <metadata key="index" value="1"/>\n'
    '    <object identify_id="176" name="Fensterbank.stl" skipped="false"/>\n'
    "  </plate>\n</config>\n"
)


def _sliced_with_unescaped_quotes(path: Path | None = None) -> bytes:
    """A slice of ours from before the repair: the CLI's unescaped quotes in model_settings.config."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        zf.writestr("Metadata/plate_1.gcode", "G0\n")
        zf.writestr("Metadata/model_settings.config", MODEL_SETTINGS)
        zf.writestr("Metadata/slice_info.config", SLICE_INFO)
    if path is not None:
        path.write_bytes(buffer.getvalue())
    return buffer.getvalue()


def _model_settings_parse(zip_bytes: bytes) -> bool:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        try:
            ET.fromstring(zf.read("Metadata/model_settings.config"))
        except ET.ParseError:
            return False
    return True


@pytest.fixture
def base_dir(monkeypatch, tmp_path):
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "base_dir", tmp_path)
    return tmp_path


class TestPlateNames:
    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_archive(self, async_client: AsyncClient, archive_factory, printer_factory, base_dir):
        _sliced_with_unescaped_quotes(base_dir / "sliced.3mf")
        printer = await printer_factory()
        archive = await archive_factory(printer.id, filename="sliced.3mf", file_path="sliced.3mf")

        response = await async_client.get(f"/api/v1/archives/{archive.id}/plates")

        assert response.status_code == 200, response.text
        assert [plate["name"] for plate in response.json()["plates"]] == ["Logo Ver."]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_library(self, async_client: AsyncClient, db_session, base_dir):
        from backend.app.models.library import LibraryFile

        (base_dir / "library").mkdir()
        path = base_dir / "library" / "sliced.3mf"
        _sliced_with_unescaped_quotes(path)
        lib_file = LibraryFile(
            filename="sliced.3mf", file_path="library/sliced.3mf", file_type="3mf", file_size=path.stat().st_size
        )
        db_session.add(lib_file)
        await db_session.commit()
        await db_session.refresh(lib_file)

        response = await async_client.get(f"/api/v1/library/files/{lib_file.id}/plates")

        assert response.status_code == 200, response.text
        assert [plate["name"] for plate in response.json()["plates"]] == ["Logo Ver."]


@pytest.mark.asyncio
async def test_the_slice_hands_the_cli_a_repaired_file_and_stores_one():
    """The CLI refuses its own unescaped file, and writes one again on every slice."""
    from backend.app.api.routes.library import _run_slicer_with_fallback
    from backend.app.schemas.slicer import PresetRef, SliceRequest
    from backend.app.services import preset_resolver, slicer_api, slicer_routing

    source = _sliced_with_unescaped_quotes()
    assert not _model_settings_parse(source)
    sent: list[bytes] = []

    async def slice_with_profiles(**kwargs):
        sent.append(kwargs["model_bytes"])
        return slicer_api.SliceResult(
            content=_sliced_with_unescaped_quotes(), print_time_seconds=60, filament_used_g=1.0, filament_used_mm=10.0
        )

    async def resolve(_db, _user, ref, _slot, **_kwargs) -> str:
        return json.dumps({"name": ref.id, "inherits": ref.id, "from": "User"})

    service = MagicMock()
    service.close = AsyncMock()
    service.slice_with_profiles = AsyncMock(side_effect=slice_with_profiles)
    service.resolve_profile = AsyncMock(return_value=slicer_api.ResolvedProfile(None, "sidecar_outdated"))
    # Sanitising and the repair rewrite the whole zip: they run off the event loop's thread.
    from backend.app.api.routes import library as library_routes

    loop_thread, repair_threads, sanitize_threads = threading.get_ident(), [], []
    real_repair = library_routes.repair_3mf_model_settings
    real_sanitize = library_routes.sanitize_project_settings_sentinels

    def repair(data):
        repair_threads.append(threading.get_ident())
        return real_repair(data)

    def sanitize(data):
        sanitize_threads.append(threading.get_ident())
        return real_sanitize(data)

    request = SliceRequest(
        printer_preset=PresetRef(source="local", id="1"),
        process_preset=PresetRef(source="local", id="2"),
        filament_presets=[PresetRef(source="local", id="3")],
        plate=1,
        export_3mf=True,
    )
    with (
        patch.object(preset_resolver, "resolve_preset_ref", new=AsyncMock(side_effect=resolve)),
        patch.object(
            slicer_routing,
            "resolve_slicer",
            new=AsyncMock(return_value=slicer_routing.SlicerTarget("bambu_studio", base_url="http://x")),
        ),
        patch.object(slicer_api, "SlicerApiService", return_value=service),
        patch.object(slicer_api, "get_stall_timeout_seconds", new=AsyncMock(return_value=60.0)),
        patch.object(library_routes, "repair_3mf_model_settings", side_effect=repair),
        patch.object(library_routes, "sanitize_project_settings_sentinels", side_effect=sanitize),
    ):
        result, _embedded = await _run_slicer_with_fallback(
            SimpleNamespace(get=AsyncMock(return_value=None)),
            model_bytes=source,
            model_filename="sliced.3mf",
            request=request,
        )

    assert sent, "the slice reached the sidecar"
    assert repair_threads and loop_thread not in repair_threads
    assert sanitize_threads and loop_thread not in sanitize_threads
    assert _model_settings_parse(sent[0])
    assert result is not None
    assert _model_settings_parse(result.content)
