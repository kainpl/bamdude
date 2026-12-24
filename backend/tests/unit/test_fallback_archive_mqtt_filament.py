"""Tests for _extract_filament_data_from_mqtt (#1533 + #1533 follow-up).

The helper cuts what it writes at the columns' own length, whole colours only: every filament of a print fits
(m322, upstream C21).
"""

from backend.app.main import _extract_filament_data_from_mqtt
from backend.app.models.archive import PrintArchive


def _ams_unit(unit_id: int, trays: list[dict]) -> dict:
    return {"id": unit_id, "tray": trays}


def _tray(tray_id: int, ttype: str | None, color: str | None) -> dict:
    out: dict = {"id": tray_id}
    if ttype is not None:
        out["tray_type"] = ttype
    if color is not None:
        out["tray_color"] = color
    return out


class TestExtractFilamentDataFromMqtt:
    def test_empty_payload_returns_empty_dict(self):
        assert _extract_filament_data_from_mqtt({}) == {}
        assert _extract_filament_data_from_mqtt({"ams": None}) == {}
        assert _extract_filament_data_from_mqtt({"ams": {}}) == {}
        assert _extract_filament_data_from_mqtt({"ams": {"ams": []}}) == {}

    def test_no_loaded_slots_returns_empty(self):
        data = {"ams": {"ams": [_ams_unit(0, [_tray(0, None, None), _tray(1, "", "")])]}}
        assert _extract_filament_data_from_mqtt(data) == {}

    def test_no_mapping_lists_all_loaded_slots_sorted(self):
        data = {
            "ams": {
                "ams": [
                    _ams_unit(
                        0,
                        [
                            _tray(0, "PLA", "FF0000"),
                            _tray(1, "PETG", "00FF00"),
                            _tray(2, "ABS", "0000FF"),
                        ],
                    ),
                ],
            },
        }
        result = _extract_filament_data_from_mqtt(data)
        assert result == {"filament_type": "PLA, PETG, ABS", "filament_color": "#FF0000,#00FF00,#0000FF"}

    def test_ams_mapping_narrows_to_used_slots(self):
        data = {
            "ams": {
                "ams": [
                    _ams_unit(
                        0,
                        [
                            _tray(0, "PLA", "FF0000"),
                            _tray(1, "PETG", "00FF00"),
                            _tray(2, "ABS", "0000FF"),
                            _tray(3, "TPU", "FFFF00"),
                        ],
                    ),
                ],
            },
        }
        result = _extract_filament_data_from_mqtt(data, ams_mapping=[3, 0, 1])
        assert result == {"filament_type": "TPU, PLA, PETG", "filament_color": "#FFFF00,#FF0000,#00FF00"}

    def test_ams_mapping_with_vt_tray_sentinels_filtered_out(self):
        data = {
            "ams": {
                "ams": [
                    _ams_unit(
                        0,
                        [
                            _tray(0, "PLA", "FF0000"),
                            _tray(1, "PETG", "00FF00"),
                        ],
                    ),
                ],
            },
        }
        result = _extract_filament_data_from_mqtt(data, ams_mapping=[-1, 0, 1])
        assert result == {"filament_type": "PLA, PETG", "filament_color": "#FF0000,#00FF00"}

    def test_dual_ams_global_ids_use_unit4_offset(self):
        data = {
            "ams": {
                "ams": [
                    _ams_unit(0, [_tray(0, "PLA", "FF0000")]),
                    _ams_unit(1, [_tray(0, "PETG-CF", "112233")]),
                ],
            },
        }
        result = _extract_filament_data_from_mqtt(data, ams_mapping=[4, 0])
        assert result == {"filament_type": "PETG-CF, PLA", "filament_color": "#112233,#FF0000"}

    def test_mapping_pointing_at_unknown_slot_falls_through_to_known_only(self):
        data = {"ams": {"ams": [_ams_unit(0, [_tray(0, "PLA", "FF0000")])]}}
        result = _extract_filament_data_from_mqtt(data, ams_mapping=[7, 0])
        assert result == {"filament_type": "PLA", "filament_color": "#FF0000"}

    def test_mapping_entirely_unknown_returns_empty(self):
        data = {"ams": {"ams": [_ams_unit(0, [_tray(0, "PLA", "FF0000")])]}}
        assert _extract_filament_data_from_mqtt(data, ams_mapping=[5, 6]) == {}

    def test_color_truncation_at_our_column_limit(self):
        """A print may name one slot often: whatever the mapping holds, the column does."""
        trays = [_tray(i, "PLA", f"{i:06X}FF") for i in range(4)]
        data = {"ams": {"ams": [_ams_unit(0, trays)]}}
        result = _extract_filament_data_from_mqtt(data, ams_mapping=[0, 1, 2, 3] * 40)
        colors = result["filament_color"].split(",")
        assert len(result["filament_color"]) <= PrintArchive.filament_color.type.length
        assert all(len(c) == 7 and c.startswith("#") for c in colors)

    def test_every_colour_of_a_print_from_three_units_is_kept(self):
        units = [_ams_unit(u, [_tray(i, "PLA", f"{u * 4 + i + 1:06X}FF") for i in range(4)]) for u in range(3)]
        result = _extract_filament_data_from_mqtt({"ams": {"ams": units}}, ams_mapping=list(range(12)))
        assert result["filament_color"].split(",") == [f"#{i + 1:06X}" for i in range(12)]

    def test_type_truncation_at_column_limit(self):
        """Many long material names must not exceed the column."""
        data = {
            "ams": {"ams": [_ams_unit(u, [_tray(i, f"PETG-{u}{i}" * 4, None) for i in range(4)]) for u in range(8)]}
        }
        result = _extract_filament_data_from_mqtt(data)
        assert "filament_type" in result
        assert len(result["filament_type"]) <= PrintArchive.filament_type.type.length

    def test_color_missing_only_emits_type(self):
        data = {"ams": {"ams": [_ams_unit(0, [_tray(0, "PLA", None)])]}}
        result = _extract_filament_data_from_mqtt(data)
        assert result == {"filament_type": "PLA"}


class TestCallbackWrapperShape:
    """Regression for the wrapper shape bambu_mqtt hands on_print_start at
    runtime (#1533 follow-up) — the inner-only lookup returned {} for every
    real print, leaving fallback archives' filament fields NULL."""

    def test_callback_wrapper_payload_resolves_raw_data_path(self):
        inner = {"ams": {"ams": [_ams_unit(0, [_tray(0, "PETG", "FFFFFFFF")])]}}
        wrapper = {
            "filename": "/data/Metadata/plate_1.gcode",
            "subtask_name": "xyz-10mm-calibration-cube",
            "remaining_time": 1200,
            "raw_data": inner,
            "ams_mapping": [0],
        }
        result = _extract_filament_data_from_mqtt(wrapper, ams_mapping=[0])
        assert result == {"filament_type": "PETG", "filament_color": "#FFFFFF"}

    def test_wrapper_with_no_ams_mapping_falls_back_to_all_loaded(self):
        inner = {"ams": {"ams": [_ams_unit(0, [_tray(0, "PLA", "FF0000"), _tray(1, "PETG", "00FF00")])]}}
        wrapper = {"raw_data": inner}
        result = _extract_filament_data_from_mqtt(wrapper)
        assert result == {"filament_type": "PLA, PETG", "filament_color": "#FF0000,#00FF00"}


class TestTypesAreJoinedLikeEveryOtherWriter:
    """Every other writer of ``filament_type`` joins with comma + space and
    names a material once; this one must too (upstream 30b7513bf)."""

    def test_two_slots_of_one_material_name_it_once(self):
        data = {"ams": {"ams": [_ams_unit(0, [_tray(0, "PLA", "FF0000"), _tray(1, "PLA", "00FF00")])]}}
        result = _extract_filament_data_from_mqtt(data)
        assert result == {"filament_type": "PLA", "filament_color": "#FF0000,#00FF00"}

    def test_order_of_first_appearance_is_kept(self):
        trays = [_tray(0, "PETG", "111111"), _tray(1, "PLA", "222222"), _tray(2, "PETG", "333333")]
        data = {"ams": {"ams": [_ams_unit(0, trays)]}}
        assert _extract_filament_data_from_mqtt(data)["filament_type"] == "PETG, PLA"


class TestStoredAsTheArchiveStoresColours:
    """Upstream 879acdbf1: a no-3MF archive stored the printer's ``RRGGBBAA`` and its
    colour chips were empty; an AMS-HT's filament was looked up as a 4-slot unit's."""

    def test_the_alpha_channel_is_dropped_and_the_hash_added(self):
        data = {"ams": {"ams": [_ams_unit(0, [_tray(0, "PLA", "ff8800FF"), _tray(1, "PETG", "00FF0080")])]}}
        assert _extract_filament_data_from_mqtt(data)["filament_color"] == "#FF8800,#00FF00"

    def test_a_value_that_is_no_colour_is_no_colour(self):
        data = {"ams": {"ams": [_ams_unit(0, [_tray(0, "PLA", "n/a"), _tray(1, "PETG", "00FF00FF")])]}}
        assert _extract_filament_data_from_mqtt(data) == {"filament_type": "PLA, PETG", "filament_color": "#00FF00"}

    def test_the_column_never_ends_in_half_a_colour(self):
        trays = [_tray(i, "PLA", f"{i:06X}FF") for i in range(4)]
        data = {"ams": {"ams": [_ams_unit(u, trays) for u in range(4)]}}
        colors = _extract_filament_data_from_mqtt(data)["filament_color"].split(",")
        assert len(colors) == 16
        assert all(len(c) == 7 and c.startswith("#") for c in colors)

    def test_an_ams_ht_is_its_own_global_id(self):
        data = {
            "ams": {
                "ams": [
                    _ams_unit(0, [_tray(0, "PLA", "FF0000FF")]),
                    _ams_unit(128, [_tray(0, "PA-CF", "101010FF")]),
                    _ams_unit(129, [_tray(0, "PETG", "00FF00FF")]),
                ],
            },
        }
        assert _extract_filament_data_from_mqtt(data, ams_mapping=[128]) == {
            "filament_type": "PA-CF",
            "filament_color": "#101010",
        }
        assert _extract_filament_data_from_mqtt(data, ams_mapping=[129, 0]) == {
            "filament_type": "PETG, PLA",
            "filament_color": "#00FF00,#FF0000",
        }
