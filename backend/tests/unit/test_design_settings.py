"""Carrying a designer's own process tweaks across a re-slice (#2622).

A published model often deviates from the stock preset on purpose — five walls,
100 % infill, a 0.1 mm first layer. Re-slicing it for another printer dropped all
of it, because ``--load-settings`` is authoritative and the picked process preset
wins over the file's embedded config.

The deviation list does not have to be computed: BambuStudio writes it into the
3MF as ``different_settings_to_system``, laid out ``[process, *filaments,
printer]``. Two things carry the risk, and both are pinned here — **reading the
right slot**, because taking the printer slot for the process slot would carry
the designer's ``machine_start_gcode`` onto a foreign machine, and **which keys
are safe**, because a speed tuned for their kinematics can be merely wrong on the
target or outside the range its profile accepts, which fails the slice outright.
"""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from backend.app.services.design_settings import (
    apply_design_overrides,
    extract_design_process_overrides,
    file_slicer,
    is_printer_coupled,
    overrides_from_config,
)


def _config(changed: list[str], filaments: int = 1, **values):
    return {
        "different_settings_to_system": changed,
        "filament_settings_id": [f"F{i}" for i in range(filaments)],
        **values,
    }


def _three_mf(config: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Metadata/project_settings.config", json.dumps(config))
    return buf.getvalue()


class TestReadingTheRightSlot:
    def test_the_process_slot_is_index_zero(self) -> None:
        cfg = _config(
            ["wall_loops;sparse_infill_density", "filament_prime_volume", "machine_start_gcode"],
            filaments=1,
            wall_loops=5,
            sparse_infill_density="100%",
            machine_start_gcode="G28",
        )

        keys = [o.key for o in overrides_from_config(cfg)]

        assert keys == ["sparse_infill_density", "wall_loops"]
        assert "machine_start_gcode" not in keys, "that is the PRINTER slot"

    def test_a_length_that_contradicts_the_filament_count_is_refused(self) -> None:
        """The array should be 1 + filaments + 1. A file that disagrees with
        itself is one we do not understand, and guessing the index is how the
        designer's machine G-code would end up in the process slot."""
        cfg = _config(["wall_loops", "machine_start_gcode"], filaments=3, wall_loops=5)

        assert overrides_from_config(cfg) == []

    def test_the_expected_length_is_accepted_at_several_slot_counts(self) -> None:
        for filaments in (1, 2, 3, 4):
            changed = ["wall_loops"] + ["x"] * filaments + ["machine_start_gcode"]
            cfg = _config(changed, filaments=filaments, wall_loops=4)
            assert [o.key for o in overrides_from_config(cfg)] == ["wall_loops"], filaments

    def test_a_key_listed_but_absent_from_the_config_is_skipped(self) -> None:
        """Slicers rename keys between versions; there is nothing to carry."""
        cfg = _config(["wall_loops;renamed_away", "f", "p"], filaments=1, wall_loops=5)

        assert [o.key for o in overrides_from_config(cfg)] == ["wall_loops"]

    def test_a_file_without_the_field_offers_nothing(self) -> None:
        assert overrides_from_config({"wall_loops": 5}) == []
        assert overrides_from_config({}) == []
        assert overrides_from_config(None) == []


class TestWhichKeysAreSafe:
    def test_design_intent_is_not_printer_coupled(self) -> None:
        for key in ("wall_loops", "sparse_infill_density", "initial_layer_print_height", "enable_support", "brim_type"):
            assert is_printer_coupled(key) is False, key

    def test_machine_tuned_families_are(self) -> None:
        # Real files carry all of these in the process slot.
        for key in (
            "inner_wall_speed",
            "outer_wall_speed",
            "prime_tower_max_speed",
            "default_acceleration",
            "travel_acceleration",
            "initial_layer_jerk",
            "overhang_fan_speed",
            "nozzle_temperature_initial_layer",
        ):
            assert is_printer_coupled(key) is True, key

    def test_the_flag_reaches_the_caller(self) -> None:
        """The UI ticks intent by default and leaves machine-tuned values for the
        user to opt into — it can only do that if the flag survives."""
        cfg = _config(["wall_loops;inner_wall_speed", "f", "p"], wall_loops=5, inner_wall_speed=200)

        by_key = {o.key: o.printer_coupled for o in overrides_from_config(cfg)}

        assert by_key == {"wall_loops": False, "inner_wall_speed": True}


class TestApplying:
    _OVERRIDES = None

    def _overrides(self):
        cfg = _config(["wall_loops;inner_wall_speed", "f", "p"], wall_loops=5, inner_wall_speed=200)
        return overrides_from_config(cfg)

    def test_only_the_named_keys_are_written(self) -> None:
        """Authoritative selection: offering a key is not choosing it."""
        out = json.loads(apply_design_overrides('{"wall_loops": 2}', self._overrides(), ["wall_loops"]))

        assert out["wall_loops"] == 5
        assert "inner_wall_speed" not in out

    def test_a_key_the_source_does_not_record_is_not_invented(self) -> None:
        out = json.loads(apply_design_overrides('{"wall_loops": 2}', self._overrides(), ["sparse_infill_density"]))

        assert out == {"wall_loops": 2}

    def test_selecting_nothing_leaves_the_profile_untouched(self) -> None:
        assert apply_design_overrides('{"wall_loops": 2}', self._overrides(), []) == '{"wall_loops": 2}'

    @pytest.mark.parametrize("key", ["post_process", "slicing_pipeline_plugin", "plugins", "printer_agent"])
    def test_a_key_that_names_a_program_is_not_carried(self, key) -> None:
        """The file's own settings are no way to put a program into the slice: the door refuses what the
        slice request's own door refuses (`process_overrides.REFUSED_KEYS`)."""
        overrides = overrides_from_config(_config([f"{key};wall_loops", "f", "p"], wall_loops=5, **{key: "/bin/sh x"}))

        out = json.loads(apply_design_overrides('{"wall_loops": 2}', overrides, [key, "wall_loops"]))

        assert out == {"wall_loops": 5}

    def test_only_a_program_selected_leaves_the_profile_untouched(self) -> None:
        overrides = overrides_from_config(_config(["post_process", "f", "p"], post_process="/bin/sh x"))

        assert apply_design_overrides('{"wall_loops": 2}', overrides, ["post_process"]) == '{"wall_loops": 2}'

    def test_unparseable_json_degrades_to_a_plain_slice(self) -> None:
        """A bad input must not fail the slice — it falls back to the picked
        preset, which is exactly the pre-feature behaviour."""
        assert apply_design_overrides("{not json", self._overrides(), ["wall_loops"]) == "{not json"


class TestReadingFromAFile:
    def test_a_real_zip_round_trips(self) -> None:
        cfg = _config(["wall_loops", "f", "p"], wall_loops=5)

        assert [o.key for o in extract_design_process_overrides(_three_mf(cfg))] == ["wall_loops"]

    def test_a_file_that_is_not_a_zip_offers_nothing(self) -> None:
        assert extract_design_process_overrides(b"not a zip") == []

    def test_a_zip_without_project_settings_offers_nothing(self) -> None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("3D/3dmodel.model", "<model/>")

        assert extract_design_process_overrides(buf.getvalue()) == []


def _model_zip(head: str | None, header: dict[str, str] | None = None, version: str | None = None) -> zipfile.ZipFile:
    """A 3MF with the model's metadata ``head``, ``slice_info.config``'s ``header`` items and
    ``project_settings.config``'s ``version``, each only when given – as the slicers write them."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        if head is not None:
            zf.writestr("3D/3dmodel.model", f'<?xml version="1.0"?><model unit="millimeter">{head}<resources/></model>')
        if header is not None:
            items = "".join(f'    <header_item key="{k}" value="{v}"/>\n' for k, v in header.items())
            zf.writestr(
                "Metadata/slice_info.config",
                f'<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <header>\n{items}  </header>\n'
                '  <plate><metadata key="index" value="1"/></plate>\n</config>\n',
            )
        if version is not None:
            zf.writestr(
                "Metadata/project_settings.config",
                json.dumps({"from": "project", "name": "project_settings", "version": version}),
            )
    buf.seek(0)
    return zipfile.ZipFile(buf)


def _bambu_header(version: str = "02.09.02.65") -> dict[str, str]:
    return {"X-BBL-Client-Type": "slicer", "X-BBL-Client-Version": version}


class TestWhichSlicerWroteTheFile:
    """The dialog sends a value the two slicers read differently only to the one that wrote it.

    The shapes are the ones each release writes (``bbs_3mf.cpp`` of Bambu Studio 02.09 and of OrcaSlicer by tag):
    OrcaSlicer 2.4+ add ``OrcaSlicer-Version`` to slice_info's header and a model mark of their own, 1.9–2.3 write
    their own version where Bambu Studio writes its, 1.6–1.8 Bambu Studio's form everywhere."""

    def test_orcaslicer_2_4_and_later(self) -> None:
        head = (
            '<metadata name="Application">BambuStudio-02.08.01.55</metadata>'
            '<metadata name="OrcaSlicer">2.5.4</metadata>'
        )
        header = {**_bambu_header("02.08.01.55"), "OrcaSlicer-Version": "2.5.4"}
        assert file_slicer(_model_zip(head, header, "02.08.01.55")) == "orcaslicer"

    def test_orcaslicers_minimal_published_file_is_told_by_its_header(self) -> None:
        """A minimal published 3MF erases every model mark; slice_info's header still names OrcaSlicer."""
        header = {**_bambu_header("02.08.01.55"), "OrcaSlicer-Version": "2.5.4"}
        assert file_slicer(_model_zip('<metadata name="Title">Cube</metadata>', header, "02.08.01.55")) == (
            "orcaslicer"
        )

    def test_orcaslicer_1_9_to_2_3_write_their_own_version(self) -> None:
        """No model mark of its own: Application ``BambuStudio-2.3.1`` and the project's version 2.3.1."""
        head = '<metadata name="Application">BambuStudio-2.3.1</metadata>'
        assert file_slicer(_model_zip(head, _bambu_header("02.03.01.00"), "2.3.1")) == "orcaslicer"

    @pytest.mark.parametrize("application", ["BambuStudio-2.0.0-dev", "BambuStudio-1.9.1"])
    def test_their_application_alone_says_so(self, application: str) -> None:
        assert file_slicer(_model_zip(f'<metadata name="Application">{application}</metadata>')) == "orcaslicer"

    def test_their_project_version_alone_says_so(self) -> None:
        assert file_slicer(_model_zip(None, None, "2.2.0")) == "orcaslicer"

    def test_bambu_studio(self) -> None:
        head = '<metadata name="Application">BambuStudio-02.09.02.65</metadata>'
        assert file_slicer(_model_zip(head, _bambu_header(), "02.09.02.65")) == "bambu_studio"

    def test_bambu_studio_names_only_its_application(self) -> None:
        assert file_slicer(_model_zip('<metadata name="Application">BambuStudio-02.04.00.70</metadata>')) == (
            "bambu_studio"
        )

    def test_bambu_studio_saving_an_orcaslicer_file_again(self) -> None:
        """Bambu Studio keeps the model's metadata it loaded, OrcaSlicer's mark among them, and writes its own
        header, version and Application: the settings are Bambu Studio's."""
        head = (
            '<metadata name="Application">BambuStudio-02.09.02.65</metadata>'
            '<metadata name="OrcaSlicer">2.5.4</metadata>'
        )
        assert file_slicer(_model_zip(head, _bambu_header(), "02.09.02.65")) == "bambu_studio"

    def test_orcaslicers_model_mark_stands_without_a_header(self) -> None:
        head = (
            '<metadata name="Application">BambuStudio-02.08.01.55</metadata>'
            '<metadata name="OrcaSlicer">2.5.4</metadata>'
        )
        assert file_slicer(_model_zip(head)) == "orcaslicer"

    def test_orcaslicer_before_1_9_reads_as_bambu_studio(self) -> None:
        """OrcaSlicer 1.6–1.8 wrote Bambu Studio's version form in every place: no mark tells them apart."""
        head = '<metadata name="Application">BambuStudio-01.07.07.89</metadata>'
        assert file_slicer(_model_zip(head, _bambu_header("01.07.07.89"), "01.07.07.89")) == "bambu_studio"

    def test_bambu_studios_header_or_version_without_an_application(self) -> None:
        """A model that names no application (a minimal export) is Bambu Studio's by slice_info's header or the
        project's version in its form – or OrcaSlicer's before 1.9, which wrote the same."""
        title = '<metadata name="Title">Cube</metadata>'
        assert file_slicer(_model_zip(title, _bambu_header())) == "bambu_studio"
        assert file_slicer(_model_zip(title, None, "02.09.02.65")) == "bambu_studio"

    def test_a_minimal_export_says_nothing(self) -> None:
        assert file_slicer(_model_zip('<metadata name="Title">Cube</metadata>')) is None

    def test_a_name_in_the_mesh_is_not_the_files_slicer(self) -> None:
        """Only the head before the resources is read; an object's own metadata is not the file's."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "3D/3dmodel.model",
                '<model><metadata name="Application">BambuStudio-02.04.00.70</metadata><resources>'
                '<object><metadata name="OrcaSlicer">2.3.2</metadata></object></resources></model>',
            )
        buf.seek(0)
        assert file_slicer(zipfile.ZipFile(buf)) == "bambu_studio"

    def test_a_file_without_a_model_says_nothing(self) -> None:
        assert file_slicer(_model_zip(None)) is None


class TestThePickedPresetWins:
    """Layer height IS the process preset ("0.08mm High Quality"); carrying the file's
    over an explicit pick sliced at 0.2 under a dropdown reading 0.08 (upstream 7e77bf58)."""

    def test_layer_heights_are_preset_defining(self) -> None:
        overrides = overrides_from_config(
            _config(
                ["layer_height;initial_layer_print_height;wall_loops", "", ""],
                layer_height="0.2",
                initial_layer_print_height="0.3",
                wall_loops="5",
            )
        )
        flags = {o.key: o.preset_defining for o in overrides}
        assert flags == {"initial_layer_print_height": True, "layer_height": True, "wall_loops": False}

    def test_the_flag_reaches_the_wire(self) -> None:
        (only,) = overrides_from_config(_config(["layer_height", "", ""], layer_height="0.2"))
        assert only._asdict()["preset_defining"] is True
