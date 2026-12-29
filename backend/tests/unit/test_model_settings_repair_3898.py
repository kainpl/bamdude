"""model_settings.config with the slicer's unescaped quotes is repaired (upstream #3898).

Bambu Studio's command-line slicer, given settings files, writes list values
such as ``compatible_printers`` with their own quotes unescaped
(BambuStudio#9699). The XML then does not parse: Bambu Studio refuses the
file, a re-slice fails, and our readers lose the plate names and the slots a
plate prints with. The lines below are the ones from the reporter's file.
"""

import io
import threading
import zipfile

import defusedxml.ElementTree as ET
import pytest

from backend.app.services import slicer_api
from backend.app.services.slicer_3mf_convert import plate_used_slots
from backend.app.services.slicer_routing import SlicerTarget
from backend.app.services.threemf_parser_core import parse_plates_from_3mf
from backend.app.utils.threemf_tools import (
    extract_plate_extruder_set_from_3mf,
    read_model_settings,
    repair_3mf_model_settings,
    repair_model_settings_xml,
)

BROKEN = b"""<?xml version="1.0" encoding="UTF-8"?>
<config>
  <object id="2">
    <metadata key="name" value="Fensterbank.stl"/>
    <metadata key="extruder" value="2"/>
    <metadata key="compatible_printers" value=""Bambu Lab H3C 0.4 nozzle""/>
    <metadata key="compatible_printers_condition" value=""/>
    <metadata key="print_extruder_variant" value=""Direct Drive Standard";"Direct Drive High Flow""/>
  </object>
  <plate>
    <metadata key="plater_id" value="1"/>
    <metadata key="plater_name" value="Logo Ver."/>
    <model_instance>
      <metadata key="object_id" value="2"/>
    </model_instance>
  </plate>
</config>
"""


# Not a form any slicer writes: the safe parser refuses its entities whatever the repair does.
WITH_ENTITIES = b"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE config [<!ENTITY printer "Bambu Lab H3C">]>
<config>
  <plate>
    <metadata key="plater_id" value="1"/>
  </plate>
</config>
"""


def _3mf(model_settings: bytes, **extra: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/3dmodel.model", b"<model/>")
        zf.writestr("Metadata/model_settings.config", model_settings)
        for name, data in extra.items():
            zf.writestr(name, data)
    return buffer.getvalue()


def _values(root, key: str) -> list[str]:
    return [m.get("value") for m in root.iter("metadata") if m.get("key") == key]


class TestRepairModelSettingsXml:
    def test_the_reported_file_did_not_parse(self):
        with pytest.raises(ET.ParseError):
            ET.fromstring(BROKEN)

    def test_the_quotes_become_part_of_the_value(self):
        root = ET.fromstring(repair_model_settings_xml(BROKEN))
        assert _values(root, "compatible_printers") == ['"Bambu Lab H3C 0.4 nozzle"']
        assert _values(root, "print_extruder_variant") == ['"Direct Drive Standard";"Direct Drive High Flow"']

    def test_values_without_quotes_are_kept(self):
        root = ET.fromstring(repair_model_settings_xml(BROKEN))
        assert _values(root, "compatible_printers_condition") == [""]
        assert _values(root, "plater_name") == ["Logo Ver."]
        assert _values(root, "name") == ["Fensterbank.stl"]

    def test_a_file_the_safe_parser_refuses_is_returned_as_it_is(self):
        assert repair_model_settings_xml(WITH_ENTITIES) is WITH_ENTITIES
        broken_too = WITH_ENTITIES.replace(b'value="1"', b'value=""1""')
        assert repair_model_settings_xml(broken_too) is broken_too

    def test_a_file_that_parses_is_returned_as_it_is(self):
        good = BROKEN.replace(b'""Bambu Lab H3C 0.4 nozzle""', b'"&quot;x&quot;"').replace(
            b'""Direct Drive Standard";"Direct Drive High Flow""', b'"y"'
        )
        assert repair_model_settings_xml(good) is good

    def test_a_file_the_repair_cannot_mend_is_returned_as_it_is(self):
        broken = BROKEN + b"<unclosed>"
        assert repair_model_settings_xml(broken) is broken


class TestRepair3mf:
    def test_only_model_settings_changes(self):
        source = _3mf(BROKEN, **{"Metadata/plate_1.gcode": b"G28\n"})
        repaired = repair_3mf_model_settings(source)
        with zipfile.ZipFile(io.BytesIO(source)) as before, zipfile.ZipFile(io.BytesIO(repaired)) as after:
            assert before.namelist() == after.namelist()
            assert after.read("Metadata/plate_1.gcode") == b"G28\n"
            assert after.read("3D/3dmodel.model") == b"<model/>"
            ET.fromstring(after.read("Metadata/model_settings.config"))

    def test_a_valid_3mf_is_returned_as_it_is(self):
        source = _3mf(b"<config/>")
        assert repair_3mf_model_settings(source) is source

    def test_a_3mf_the_safe_parser_refuses_is_returned_as_it_is(self):
        data = _3mf(WITH_ENTITIES)
        assert repair_3mf_model_settings(data) is data

    def test_its_plate_slots_are_unknown(self):
        """Unknown, so every slot counts as used – never a refusal of the slice."""
        assert plate_used_slots(_3mf(WITH_ENTITIES), 1) is None

    def test_not_a_zip_is_returned_as_it_is(self):
        assert repair_3mf_model_settings(b"not a zip") == b"not a zip"


class TestReaders:
    def test_read_model_settings_reads_a_broken_file(self):
        with zipfile.ZipFile(io.BytesIO(_3mf(BROKEN))) as zf:
            assert _values(read_model_settings(zf), "plater_name") == ["Logo Ver."]

    def test_the_plate_extruders_are_found_in_a_broken_file(self):
        with zipfile.ZipFile(io.BytesIO(_3mf(BROKEN))) as zf:
            assert extract_plate_extruder_set_from_3mf(zf, 1) == {2}

    def test_the_shared_plates_reader_names_the_plate(self):
        """The archive, library, printer and queue plates all read through it."""
        with zipfile.ZipFile(io.BytesIO(_3mf(BROKEN, **{"Metadata/plate_1.gcode": b"G28\n"}))) as zf:
            plates = parse_plates_from_3mf(zf)
        assert [(p["index"], p["name"]) for p in plates] == [(1, "Logo Ver.")]
        assert plates[0]["objects"] == ["Fensterbank.stl"]


@pytest.mark.asyncio
async def test_the_preview_slice_is_handed_repaired_model_settings(monkeypatch):
    """A file sliced before carries the CLI's unescaped quotes, and the CLI
    refuses to load it again."""
    from backend.app.services import slice_preview

    sent: list[bytes] = []

    class _Service:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def slice_without_profiles(self, *, model_bytes, **_kwargs):
            sent.append(model_bytes)
            raise slice_preview.SlicerApiError("stop here")

    monkeypatch.setattr(slicer_api, "SlicerApiService", _Service)
    slice_preview._preview_cache.clear()
    # Sanitising and the repair rewrite the whole zip: they run off the event loop's thread.
    loop_thread, repair_threads, sanitize_threads = threading.get_ident(), [], []
    real_repair = slice_preview.repair_3mf_model_settings
    real_sanitize = slice_preview.sanitize_project_settings_sentinels

    def repair(data):
        repair_threads.append(threading.get_ident())
        return real_repair(data)

    def sanitize(data):
        sanitize_threads.append(threading.get_ident())
        return real_sanitize(data)

    monkeypatch.setattr(slice_preview, "repair_3mf_model_settings", repair)
    monkeypatch.setattr(slice_preview, "sanitize_project_settings_sentinels", sanitize)

    await slice_preview.get_preview_filaments(
        kind="library",
        source_id=1,
        plate_id=1,
        file_bytes=_3mf(BROKEN),
        file_name="m.3mf",
        target=SlicerTarget("bambu_studio", base_url="http://sidecar"),
    )

    assert sent, "the preview slice ran"
    assert repair_threads and loop_thread not in repair_threads
    assert sanitize_threads and loop_thread not in sanitize_threads
    with zipfile.ZipFile(io.BytesIO(sent[0])) as zf:
        ET.fromstring(zf.read("Metadata/model_settings.config"))
