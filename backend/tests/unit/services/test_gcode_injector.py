"""The G-code header and the placeholders of an injected snippet (#422 / A.17).

Where a snippet lands in the plate: ``test_gcode_patcher_pipeline.py``.
"""

from backend.app.services.gcode_injector import parse_gcode_header, substitute_placeholders

_SAMPLE_PLATE_GCODE = """; HEADER_BLOCK_START
; total layer number: 80
; max_z_height: 16.00
; total filament length [mm] : 12155.34
; HEADER_BLOCK_END
M104 S220 ; nozzle preheat
G28 ; home
G29 ; bed mesh
M109 S220 ; wait for nozzle
; MACHINE_START_GCODE_END
G1 Z0.2 F600
G1 X10 Y10 F3000
; user print starts
"""


class TestParseHeader:
    def test_parses_simple_header(self):
        header = parse_gcode_header(_SAMPLE_PLATE_GCODE.splitlines())
        assert header["total_layer_number"] == "80"
        assert header["max_z_height"] == "16.00"
        # Units suffix should be stripped from the key
        assert header["total_filament_length"] == "12155.34"

    def test_returns_empty_when_no_header_block(self):
        assert parse_gcode_header(["M104 S220", "G28"]) == {}

    def test_stops_at_header_end(self):
        gcode = "; HEADER_BLOCK_START\n; foo: 1\n; HEADER_BLOCK_END\n; bar: 2\n"
        header = parse_gcode_header(gcode.splitlines())
        assert header == {"foo": "1"}


class TestSubstitutePlaceholders:
    def test_basic_substitution(self):
        out = substitute_placeholders("M141 Z{max_z_height}", {"max_z_height": "16.00"})
        assert out == "M141 Z16.00"

    def test_prusa_alias_resolves_to_bambu_key(self):
        # Snippet copy-pasted from PrusaSlicer uses {max_layer_z} — should
        # resolve via alias to Bambu's max_z_height (A.17 placeholder fix).
        out = substitute_placeholders("Z{max_layer_z}", {"max_z_height": "16.00"})
        assert out == "Z16.00"

    def test_unknown_placeholder_left_intact(self):
        out = substitute_placeholders("Z{unknown_key}", {"max_z_height": "16.00"})
        assert out == "Z{unknown_key}"
