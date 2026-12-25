"""The slice pipeline with Bambu Studio's mixed filaments (G01·Н §9, §10, §11).

``_run_slicer_with_fallback`` against a sidecar that records what it is sent:
the bytes per call, the process JSON and the filament profiles. No slicer runs.

- A mix edit goes into the bytes of every path; the mix's colour is the one
  of the colours that path cuts with (the file's on the slice as designed and
  the crash fallback, the final ones on the slice with profiles).
- ``enable_mixed_color_sublayer`` is written on the slice with profiles from
  the panel, the designer, the process chain, else off; never when the chain
  could not be resolved; a value written from the chain is no designer change.
- A broken mix, and a physical slot after a mix, refuse with 422.
- An old request that sent a profile for every project slot, mixes included,
  slices the physical slots only and remaps nothing.
"""

from __future__ import annotations

import json
import zipfile
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.app.api.routes.library import _run_slicer_with_fallback
from backend.app.schemas.slicer import MixEdit, PresetRef, SliceRequest
from backend.app.services import slicer_api as slicer_api_module
from backend.app.services.mix_colour import mix_colour
from backend.app.services.slice_output_check import unresolved_filament_slots
from backend.tests._fixtures.mixed_3mf import MixSpec, build, project_settings

KEY = "enable_mixed_color_sublayer"
FILE_COLOURS = ["#0086D6", "#EC008C", "#965E9E"]


def _source(*, extra: dict | None = None, mixes=None, slots: int = 3, objects=None, colours=None) -> bytes:
    """Two physical PLA slots and mix 3 of both (20/80); the plate prints the mix."""
    project = project_settings(
        slots=slots,
        mixes=mixes if mixes is not None else [MixSpec(slot=3, components="1,2", ratios="0.2000,0.8000")],
        colours=colours or FILE_COLOURS,
        extra={"printer_model": "Bambu Lab X1 Carbon", **(extra or {})},
    )
    return build(project=project, objects=objects or {1: 3})


def _project(data: bytes) -> dict:
    with zipfile.ZipFile(BytesIO(data)) as zf:
        return json.loads(zf.read("Metadata/project_settings.config"))


def _request(*, presets: int = 2, **fields) -> SliceRequest:
    return SliceRequest(
        printer_preset=PresetRef(source="standard", id="Bambu Lab X1 Carbon 0.4 nozzle"),
        process_preset=PresetRef(source="standard", id="0.20mm Standard @BBL X1C"),
        filament_presets=[PresetRef(source="local", id=f"pla-{n}") for n in range(1, presets + 1)],
        export_3mf=True,
        plate=1,
        **fields,
    )


def _sliced() -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("3D/3dmodel.model", "<model/>")
        archive.writestr(
            "Metadata/project_settings.config",
            json.dumps({"filament_settings_id": ["a", "b", "c"], "different_settings_to_system": ["", "", "", "", ""]}),
        )
        archive.writestr("Metadata/plate_1.gcode", "M1002 gcode_claim_action : 1\nM620 M\n")
    return buffer.getvalue()


def _resolve(process_values: dict | None):
    def _answer(profile_json, category):
        if category == "process":
            if process_values is None:
                return slicer_api_module.ResolvedProfile(None, "sidecar_outdated")
            return slicer_api_module.ResolvedProfile(dict(process_values), "ok")
        return slicer_api_module.ResolvedProfile(None, "sidecar_outdated")

    return AsyncMock(side_effect=_answer)


async def _run(
    request: SliceRequest,
    model: bytes,
    *,
    process_values: dict | None = None,
    crash: bool = False,
    types: dict[str, str] | None = None,
    stock: bool = False,
):
    """Slice ``model``; returns the recording sidecar and the call's outcome."""
    result = slicer_api_module.SliceResult(
        content=_sliced(), print_time_seconds=600, filament_used_g=12.0, filament_used_mm=4000.0
    )
    service = MagicMock()
    service.close = AsyncMock()
    service.resolve_profile = _resolve(process_values)
    if crash:
        service.slice_with_profiles = AsyncMock(side_effect=slicer_api_module.SlicerApiServerError("boom"))
    else:
        service.slice_with_profiles = AsyncMock(return_value=result)
    service.slice_without_profiles = AsyncMock(return_value=result)
    service.remap_filaments = AsyncMock()

    async def _preset(_db, _user, ref, slot, credential_snapshots=None):
        if slot == "printer":
            return json.dumps(
                {"name": ref.id, "printer_model": "Bambu Lab X1 Carbon", "from": "system", "type": "machine"}
            )
        if slot == "process":
            return json.dumps({"name": ref.id, "from": "system", "type": "process"})
        kind = (types or {}).get(ref.id, "PLA")
        return json.dumps({"name": ref.id, "filament_type": [kind], "from": "User", "type": "filament"})

    async def _setting(_db, key):
        return {"preferred_slicer": "bambu_studio", "bambu_studio_api_url": "http://sidecar:3000"}.get(key)

    record = MagicMock(side_effect=lambda data, keys: data)
    with (
        patch("backend.app.api.routes.settings.get_setting", new=AsyncMock(side_effect=_setting)),
        patch("backend.app.services.preset_resolver.resolve_preset_ref", new=AsyncMock(side_effect=_preset)),
        patch.object(slicer_api_module, "SlicerApiService", return_value=service),
        patch.object(slicer_api_module, "get_stall_timeout_seconds", new=AsyncMock(return_value=60.0)),
        patch("backend.app.api.routes.library.record_process_changes", new=record),
        patch("backend.app.api.routes.slicer_presets.is_stock_bambu_process", new=AsyncMock(return_value=stock)),
    ):
        outcome = await _run_slicer_with_fallback(
            SimpleNamespace(get=AsyncMock(return_value=None)),
            model_bytes=model,
            model_filename="mix.3mf",
            request=request,
            current_user_id=None,
        )
    return service, outcome, record


def _sent_bytes(mock) -> bytes:
    return mock.await_args.kwargs["model_bytes"]


def _sent_process(service) -> dict:
    return json.loads(service.slice_with_profiles.await_args.kwargs["process_profile_json"])


# --- colour by path -----------------------------------------------------------------------


async def test_as_designed_with_edited_ratios_recolours_from_file_colours():
    request = _request(
        use_embedded_settings=True,
        filament_colours=["#0090DA", "#E24585"],
        mix_edits=[MixEdit(slot=3, ratios=[50, 50])],
    )
    service, _, _ = await _run(request, _source())
    project = _project(_sent_bytes(service.slice_without_profiles))
    assert project["filament_mixed_sublayer_ratios"][2] == "0.5000,0.5000"
    assert project["filament_colour"][2] == mix_colour(FILE_COLOURS[:2], [0.5, 0.5])
    service.slice_with_profiles.assert_not_awaited()


async def test_unchanged_mix_keeps_studios_colour():
    service, _, _ = await _run(_request(filament_colours=FILE_COLOURS[:2]), _source())
    assert _project(_sent_bytes(service.slice_with_profiles))["filament_colour"][2] == "#965E9E"


async def test_profiles_path_recolours_from_final_colours():
    service, _, _ = await _run(_request(filament_colours=["#0090DA", "#E24585"]), _source())
    project = _project(_sent_bytes(service.slice_with_profiles))
    assert project["filament_colour"][2] == mix_colour(["#0090DA", "#E24585"], [0.2, 0.8])


async def test_crash_fallback_slices_file_colours():
    service, (_, used_embedded), _ = await _run(
        _request(filament_colours=["#0090DA", "#E24585"]), _source(), crash=True
    )
    assert used_embedded is True
    assert _project(_sent_bytes(service.slice_with_profiles))["filament_colour"][2] != "#965E9E"
    assert _project(_sent_bytes(service.slice_without_profiles))["filament_colour"][2] == "#965E9E"


# --- the sublayer value ---------------------------------------------------------------------


async def test_sublayer_written_from_chain_p3c():
    service, _, _ = await _run(_request(), _source(), process_values={KEY: "1"})
    assert _sent_process(service)[KEY] == "1"


async def test_sublayer_written_false_on_x1c_over_project_one():
    service, _, _ = await _run(_request(), _source(extra={KEY: "1"}), process_values={"layer_height": "0.2"})
    assert _sent_process(service)[KEY] == "0"


async def test_sublayer_not_written_when_chain_unresolved():
    service, _, _ = await _run(_request(), _source(extra={KEY: "1"}), process_values=None)
    assert KEY not in _sent_process(service)


async def test_written_sublayer_is_not_a_designer_change():
    _, _, record = await _run(_request(), _source(), process_values={KEY: "1"}, stock=True)
    assert all(KEY not in call.args[1] for call in record.call_args_list)
    # A value the panel typed is the person's, and recorded like every typed key.
    _, _, record = await _run(_request(process_overrides={KEY: "0"}), _source(), process_values={KEY: "1"}, stock=True)
    assert any(KEY in call.args[1] for call in record.call_args_list)


# --- refusals ------------------------------------------------------------------------------


async def test_broken_mix_refuses_422_with_file_number():
    with pytest.raises(HTTPException) as caught:
        await _run(_request(), _source(), types={"pla-1": "PLA", "pla-2": "PETG"})
    assert caught.value.status_code == 422
    assert "slot 3 of the file" in caught.value.detail


async def test_physical_after_mix_refuses_with_profiles_not_as_designed():
    model = _source(
        mixes=[MixSpec(slot=2, components="1,3", ratios="0.5000,0.5000")],
        colours=["#0086D6", "#965E9E", "#EC008C"],
        objects={1: 2},
    )
    with pytest.raises(HTTPException) as caught:
        await _run(_request(), model)
    assert caught.value.status_code == 422
    assert "after a mix" in caught.value.detail
    service, (_, used_embedded), _ = await _run(_request(use_embedded_settings=True), model)
    assert used_embedded is True
    service.slice_without_profiles.assert_awaited_once()


async def test_legacy_request_with_mix_presets_slices_without_remap():
    service, _, _ = await _run(_request(presets=3, filament_colours=FILE_COLOURS), _source())
    assert len(service.slice_with_profiles.await_args.kwargs["filament_profile_jsons"]) == 2
    service.remap_filaments.assert_not_awaited()


def test_output_check_does_not_count_a_mix_slot():
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "Metadata/project_settings.config",
            json.dumps(
                {
                    "filament_vendor": ["Bambu Lab", "Bambu Lab", "(Undefined)"],
                    "filament_ids": ["GFA00", "GFA00", ""],
                    "filament_is_mixed": ["0", "0", "1"],
                }
            ),
        )
    assert unresolved_filament_slots(buffer.getvalue(), export_3mf=True) == []


@pytest.mark.parametrize("embedded", [False, True], ids=["profiles", "as designed"])
async def test_a_mix_does_not_change_which_plates_are_sliced(embedded):
    """The plates of a slice of all, arranged one by one; the slots a mix prints are another list."""
    source = build(
        project=project_settings(
            slots=3,
            mixes=[MixSpec(slot=3, components="1,2", ratios="0.2000,0.8000")],
            colours=FILE_COLOURS,
            extra={"printer_model": "Bambu Lab X1 Carbon"},
        ),
        objects={1: 3, 2: 1, 3: 1, 4: 1},
        plates={1: [1], 2: [2], 3: [3], 4: [4]},
    )
    request = _request(auto_arrange=True, use_embedded_settings=embedded).model_copy(update={"plate": 0})

    service, _outcome, _ = await _run(request, source)

    sent = service.slice_without_profiles if embedded else service.slice_with_profiles
    assert [call.kwargs["plate"] for call in sent.await_args_list] == [1, 2, 3, 4]
