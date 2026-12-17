"""A plate's own map, read from ``model_settings.config`` (G01·П1 §8 step 2).

Bambu Studio 2.x keeps ``filament_map_mode`` and ``filament_maps`` per plate; only a
plate whose own mode is Manual has a map of its own. Anything unreadable is no map.
"""

from __future__ import annotations

import io
import zipfile

from backend.app.services.slicer_3mf_convert import plate_manual_maps


def _3mf_with(*, model_settings: str | None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        if model_settings is not None:
            zf.writestr("Metadata/model_settings.config", model_settings)
    return buf.getvalue()


def _plate(plate_id: int, mode: str | None, maps: str | None) -> str:
    parts = [f'<metadata key="plater_id" value="{plate_id}"/>']
    if mode is not None:
        parts.append(f'<metadata key="filament_map_mode" value="{mode}"/>')
    if maps is not None:
        parts.append(f'<metadata key="filament_maps" value="{maps}"/>')
    return "<plate>\n    " + "\n    ".join(parts) + "\n  </plate>"


def test_only_manual_plates_have_a_map():
    xml = (
        "<config>\n  "
        + "\n  ".join([_plate(1, "Manual", "2 1 2"), _plate(2, "Auto For Flush", "1 1 1"), _plate(3, None, "2 2 2")])
        + "\n</config>"
    )
    assert plate_manual_maps(_3mf_with(model_settings=xml)) == {1: [2, 1, 2]}


def test_the_mode_is_read_however_cased(tmp_path):
    xml = "<config>" + _plate(4, "manual", "1 2") + "</config>"
    path = tmp_path / "p.3mf"
    path.write_bytes(_3mf_with(model_settings=xml))
    assert plate_manual_maps(path) == {4: [1, 2]}


def test_manual_maps_of_a_malformed_file_are_none():
    assert (
        plate_manual_maps(
            _3mf_with(model_settings="<config><plate><metadata key='filament_maps' value='x y'/></plate></config>")
        )
        == {}
    )
    bad = "<config>" + _plate(1, "Manual", "1 x") + "</config>"
    assert plate_manual_maps(_3mf_with(model_settings=bad)) == {}
    assert plate_manual_maps(_3mf_with(model_settings="<config>" + _plate(1, "Manual", "") + "</config>")) == {}
    assert plate_manual_maps(_3mf_with(model_settings=None)) == {}
    assert plate_manual_maps(b"not a zip") == {}
