"""A dual-nozzle file's sides are read from what the slicer grouped (G01·П1 §7, upstream #3814).

``extract_nozzle_mapping_from_3mf`` answers which MQTT extruder each filament prints on.
Three readings sent a filament to the wrong side:

- ``extruder_nozzle_stats`` of another extruder count (an H3C project, one entry, sliced
  for an H2D) was read as "only the first extruder has nozzles" and put the whole plate
  on the left;
- the "one active extruder" shortcut beat a filament's own ``group_id``: the CLI keeps
  the source project's stats when the machine did not change, so a project designed on
  one nozzle and sliced with the map ``[2]`` says both "only the left is active" and
  ``group_id=1`` (right);
- with no ``group_id``, ``filament_nozzle_map`` was read as an extruder. In Bambu
  Studio it is a ``comDevelop`` nozzle index, typically ``{1}``; the slicer's extruder
  per filament is ``filament_map`` (from 1).
"""

from __future__ import annotations

import io
import json
import zipfile

from backend.app.utils.threemf_tools import extract_nozzle_mapping_from_3mf

H2D = {"physical_extruder_map": ["1", "0"], "nozzle_diameter": ["0.4", "0.4"]}


def _h2d_3mf(
    *,
    stats: list[str] | None,
    filaments: list[dict],
    filament_map: list[str] | None = None,
    filament_nozzle_map: list[str] | None = None,
) -> zipfile.ZipFile:
    settings = dict(H2D)
    if stats is not None:
        settings["extruder_nozzle_stats"] = stats
    if filament_map is not None:
        settings["filament_map"] = filament_map
    if filament_nozzle_map is not None:
        settings["filament_nozzle_map"] = filament_nozzle_map
    elems = "".join(
        "<filament " + " ".join(f'{k}="{v}"' for k, v in {"type": "PLA", "used_g": "3", **f}.items()) + "/>"
        for f in filaments
    )
    slice_info = f'<config><plate><metadata key="index" value="1"/>{elems}</plate></config>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Metadata/project_settings.config", json.dumps(settings))
        zf.writestr("Metadata/slice_info.config", slice_info)
    buf.seek(0)
    return zipfile.ZipFile(buf)


def test_stale_single_active_stats_yield_to_group_id():
    zf = _h2d_3mf(stats=["Standard#1", "Standard#0"], filaments=[{"id": 1, "group_id": 1}])
    assert extract_nozzle_mapping_from_3mf(zf, 1) == {1: 0}  # group 1 = slicer extruder 2 = MQTT 0


def test_stats_of_another_extruder_count_are_not_read():
    zf = _h2d_3mf(stats=["Standard#1"], filaments=[{"id": 1, "group_id": 1}])
    assert extract_nozzle_mapping_from_3mf(zf, 1) == {1: 0}


def test_stats_of_another_extruder_count_do_not_take_the_shortcut():
    # No group: one entry of an H3C project would read as "only the left is active".
    zf = _h2d_3mf(stats=["Standard#1"], filaments=[{"id": 1}], filament_map=["2"])
    assert extract_nozzle_mapping_from_3mf(zf, 1) == {1: 0}


def test_single_active_shortcut_stands_when_no_filament_is_grouped():
    zf = _h2d_3mf(stats=["Standard#0", "Standard#1"], filaments=[{"id": 1}, {"id": 2}])
    assert extract_nozzle_mapping_from_3mf(zf, 1) == {1: 0, 2: 0}


def test_priority_two_reads_filament_map_never_filament_nozzle_map():
    zf = _h2d_3mf(stats=None, filaments=[{"id": 1}], filament_map=["2"], filament_nozzle_map=["0"])
    assert extract_nozzle_mapping_from_3mf(zf, 1) == {1: 0}
    left = _h2d_3mf(stats=None, filaments=[{"id": 1}], filament_map=["1"], filament_nozzle_map=["1"])
    assert extract_nozzle_mapping_from_3mf(left, 1) == {1: 1}


def test_priority_two_without_filament_map_is_none():
    zf = _h2d_3mf(stats=None, filaments=[{"id": 1}], filament_nozzle_map=["1"])
    assert extract_nozzle_mapping_from_3mf(zf, 1) is None


def test_sidecar_map_two_names_mqtt_zero():
    """M2 (measurements/sidecar_measurements.json): Bambu Studio 02.09.02.62 through the
    sidecar, H2D, ``filamentMap`` [2]: the output's own fields, as written."""
    zf = _h2d_3mf(
        stats=["Standard#1", "Standard#1"],
        filaments=[{"id": 1, "group_id": 1, "nozzle_diameter": "0.40", "volume_type": "Standard"}],
        filament_map=["2"],
        filament_nozzle_map=["1"],
    )
    assert extract_nozzle_mapping_from_3mf(zf, 1) == {1: 0}
