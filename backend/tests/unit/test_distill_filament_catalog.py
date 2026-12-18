"""The distiller turns a slicer checkout's BBL filament profiles into the
compact identity catalog (backend/app/data/filament_catalog/). Chain-merge,
template exclusion, loud unresolvables, deterministic output — plus a golden
test over the SHIPPED files."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "distill_filament_catalog.py"


def _write(profile_dir: Path, name: str, payload: dict) -> None:
    (profile_dir / f"{name}.json").write_text(json.dumps(payload), encoding="utf-8")


@pytest.fixture
def fake_checkout(tmp_path: Path) -> Path:
    fil = tmp_path / "resources" / "profiles" / "BBL" / "filament"
    fil.mkdir(parents=True)
    _write(
        fil,
        "fdm_filament_common",
        {
            "name": "fdm_filament_common",
            "instantiation": "false",
            "filament_type": ["PLA"],
            "filament_vendor": ["Generic"],
            "nozzle_temperature_range_low": ["190"],
            "nozzle_temperature_range_high": ["240"],
            "filament_is_support": ["0"],
        },
    )
    _write(
        fil,
        "fdm_filament_pet",
        {
            "name": "fdm_filament_pet",
            "instantiation": "false",
            "inherits": "fdm_filament_common",
            "filament_type": ["PETG"],
            "nozzle_temperature_range_low": ["220"],
            "nozzle_temperature_range_high": ["260"],
        },
    )
    _write(
        fil,
        "Test PETG @base",
        {
            "name": "Test PETG @base",
            "instantiation": "false",
            "inherits": "fdm_filament_pet",
            "filament_id": "GFT99",
            "nozzle_temperature_range_high": ["270"],
        },
    )
    _write(
        fil,
        "Test PETG @BBL A1M",
        {
            "name": "Test PETG @BBL A1M",
            "instantiation": "true",
            "inherits": "Test PETG @base",
            "setting_id": "GFST99_00",
            "compatible_printers": ["Bambu Lab A1 mini 0.4 nozzle"],
        },
    )
    # A leaf whose chain never yields a filament_id — must be reported, not silently kept.
    _write(
        fil,
        "Broken @BBL A1M",
        {
            "name": "Broken @BBL A1M",
            "instantiation": "true",
            "inherits": "fdm_filament_pet",
            "setting_id": "GFSBRK_00",
            "compatible_printers": ["Bambu Lab A1 mini 0.4 nozzle"],
        },
    )
    return tmp_path


def _run(checkout: Path, out: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(checkout), "--out", str(out), "--tag", "vTEST"],
        capture_output=True,
        text=True,
    )


def test_distills_family_and_preset_with_merged_chain(fake_checkout, tmp_path):
    out = tmp_path / "cat.json"
    result = _run(fake_checkout, out)
    assert result.returncode == 0, result.stderr
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["source"]["tag"] == "vTEST"
    fam = next(f for f in data["families"] if f["filament_id"] == "GFT99")
    assert fam["alias"] == "Test PETG"
    assert fam["filament_type"] == "PETG"  # from fdm_filament_pet
    assert fam["vendor"] == "Generic"  # from fdm_filament_common
    preset = next(p for p in data["presets"] if p["setting_id"] == "GFST99_00")
    assert preset["filament_id"] == "GFT99"
    assert preset["nozzle_temp"] == [220, 270]  # low from pet, high overridden by @base
    assert preset["compatible_printers"] == ["Bambu Lab A1 mini 0.4 nozzle"]


def test_templates_are_not_presets(fake_checkout, tmp_path):
    out = tmp_path / "cat.json"
    _run(fake_checkout, out)
    names = [p["name"] for p in json.loads(out.read_text(encoding="utf-8"))["presets"]]
    assert "Test PETG @base" not in names and "fdm_filament_pet" not in names


def test_unresolvable_leaf_is_reported_and_excluded(fake_checkout, tmp_path):
    out = tmp_path / "cat.json"
    result = _run(fake_checkout, out)
    assert "Broken @BBL A1M" in result.stderr
    data = json.loads(out.read_text(encoding="utf-8"))
    assert all(p["setting_id"] != "GFSBRK_00" for p in data["presets"])


def test_vendor_index_subdirectories_are_followed(fake_checkout, tmp_path):
    """Orca's BBL.json lists profiles under sub_paths like filament/Polymaker/…
    — the distiller must follow the index, not just glob the top level."""
    profiles_root = fake_checkout / "resources" / "profiles"
    poly = profiles_root / "BBL" / "filament" / "Polymaker"
    poly.mkdir(parents=True)
    _write(
        poly,
        "Poly PLA @base",
        {
            "name": "Poly PLA @base",
            "instantiation": "false",
            "inherits": "fdm_filament_common",
            "filament_id": "GFP42",
        },
    )
    _write(
        profiles_root / "BBL" / "filament",
        "Poly PLA @BBL A1M",
        {
            "name": "Poly PLA @BBL A1M",
            "instantiation": "true",
            "inherits": "Poly PLA @base",
            "setting_id": "GFSP42_00",
            "compatible_printers": ["Bambu Lab A1 mini 0.4 nozzle"],
        },
    )
    index = {
        "name": "BBL",
        "filament_list": [
            {"name": "Poly PLA @base", "sub_path": "filament/Polymaker/Poly PLA @base.json"},
            {"name": "Poly PLA @BBL A1M", "sub_path": "filament/Poly PLA @BBL A1M.json"},
            {"name": "fdm_filament_common", "sub_path": "filament/fdm_filament_common.json"},
        ],
    }
    (profiles_root / "BBL.json").write_text(json.dumps(index), encoding="utf-8")

    out = tmp_path / "cat.json"
    result = _run(fake_checkout, out)
    assert result.returncode == 0, result.stderr
    data = json.loads(out.read_text(encoding="utf-8"))
    assert any(f["filament_id"] == "GFP42" for f in data["families"])
    preset = next(p for p in data["presets"] if p["setting_id"] == "GFSP42_00")
    assert preset["filament_id"] == "GFP42"
    # Files not named by the index are still swept up by the glob fallback:
    assert any(p["setting_id"] == "GFST99_00" for p in data["presets"])


def _library(checkout: Path, entries: dict[str, dict], ids: dict[str, str]) -> None:
    """An OrcaFilamentLibrary (>= 2.5) beside the BBL bundle: ``entries`` maps a
    sub_path under the library to its profile; ``ids`` is the Orca -> Bambu table."""
    profiles_root = checkout / "resources" / "profiles"
    for sub_path, payload in entries.items():
        path = profiles_root / "OrcaFilamentLibrary" / sub_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
    index = {
        "name": "OrcaFilamentLibrary",
        "filament_list": [{"name": payload["name"], "sub_path": sub} for sub, payload in entries.items()],
    }
    (profiles_root / "OrcaFilamentLibrary.json").write_text(json.dumps(index), encoding="utf-8")
    table = checkout / "resources" / "printers" / "bambu_filament_ids.json"
    table.parent.mkdir(parents=True, exist_ok=True)
    table.write_text(json.dumps({"filaments": {k: {"bambu_id": v} for k, v in ids.items()}}), encoding="utf-8")


def _library_brand(brand: str, product: str, orca_id: str, setting_id: str, folder: str = "BBL") -> dict[str, dict]:
    return {
        f"filament/{brand}/{product} @base.json": {
            "name": f"{product} @base",
            "instantiation": "false",
            "inherits": "fdm_filament_pet",
            "filament_id": orca_id,
            "filament_vendor": [brand],
        },
        f"filament/{brand}/{folder}/{product} @BBL base.json": {
            "name": f"{product} @BBL base",
            "instantiation": "false",
            "inherits": f"{product} @base",
        },
        f"filament/{brand}/{folder}/{product} @BBL X1C.json": {
            "name": f"{product} @BBL X1C",
            "instantiation": "true",
            "inherits": f"{product} @BBL base",
            "setting_id": setting_id,
            "compatible_printers": ["Bambu Lab X1 Carbon 0.4 nozzle"],
        },
    }


def test_the_librarys_bambu_printer_presets_are_read(fake_checkout, tmp_path):
    """OrcaSlicer 2.5 moved the BBL filaments Bambu Studio does not ship into
    OrcaFilamentLibrary/filament/<Brand>/BBL: they are BBL presets still, read
    through the library's own bases, their Orca id translated by the table."""
    _library(
        fake_checkout, _library_brand("Fiberon", "Fiberon PETG-ESD", "OFesd001", "OFSESD_00"), {"OFesd001": "GFL06"}
    )
    out = tmp_path / "cat.json"
    result = _run(fake_checkout, out)
    assert result.returncode == 0, result.stderr
    data = json.loads(out.read_text(encoding="utf-8"))
    fam = next(f for f in data["families"] if f["filament_id"] == "GFL06")
    assert (fam["alias"], fam["vendor"], fam["filament_type"]) == ("Fiberon PETG-ESD", "Fiberon", "PETG")
    preset = next(p for p in data["presets"] if p["setting_id"] == "OFSESD_00")
    assert preset["name"] == "Fiberon PETG-ESD @BBL X1C"
    assert preset["filament_id"] == "GFL06"
    assert preset["compatible_printers"] == ["Bambu Lab X1 Carbon 0.4 nozzle"]
    assert any(p["setting_id"] == "GFST99_00" for p in data["presets"])  # the bundle is read as before


def test_a_library_preset_no_printer_knows_is_counted_not_listed(fake_checkout, tmp_path):
    """An Orca id the table lacks is no id (never a family): such a library
    family and its presets stay out, said once as a count, not as errors."""
    _library(
        fake_checkout,
        {
            **_library_brand("Fiberon", "Fiberon PETG-ESD", "OFesd001", "OFSESD_00"),
            **_library_brand("BETA", "BETA ABS", "OFbeta01", "OFSBETA_00"),
        },
        {"OFesd001": "GFL06"},
    )
    out = tmp_path / "cat.json"
    result = _run(fake_checkout, out)
    assert result.returncode == 0, result.stderr
    data = json.loads(out.read_text(encoding="utf-8"))
    assert all(f["alias"] != "BETA ABS" for f in data["families"])
    assert all(p["setting_id"] != "OFSBETA_00" for p in data["presets"])
    assert "BETA ABS" not in result.stderr
    assert "1 library preset" in result.stdout
    assert "1 errors" in result.stdout  # Broken @BBL A1M alone


def test_a_library_preset_for_other_printers_is_not_read(fake_checkout, tmp_path):
    _library(
        fake_checkout,
        _library_brand("Fiberon", "Fiberon PETG-ESD", "OFesd001", "OFSESD_00", folder="Prusa"),
        {"OFesd001": "GFL06"},
    )
    out = tmp_path / "cat.json"
    result = _run(fake_checkout, out)
    assert result.returncode == 0, result.stderr
    data = json.loads(out.read_text(encoding="utf-8"))
    assert all(p["setting_id"] != "OFSESD_00" for p in data["presets"])
    assert all(f["filament_id"] != "GFL06" for f in data["families"])


def test_the_bundle_wins_a_name_both_hold(fake_checkout, tmp_path):
    """The library has its own fdm_filament_* bases; a bundle preset's chain is the bundle's."""
    entries = _library_brand("Fiberon", "Fiberon PETG-ESD", "OFesd001", "OFSESD_00")
    entries["filament/base/fdm_filament_pet.json"] = {
        "name": "fdm_filament_pet",
        "instantiation": "false",
        "filament_type": ["PCTG"],
        "nozzle_temperature_range_low": ["999"],
    }
    _library(fake_checkout, entries, {"OFesd001": "GFL06"})
    out = tmp_path / "cat.json"
    _run(fake_checkout, out)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert next(f for f in data["families"] if f["filament_id"] == "GFT99")["filament_type"] == "PETG"
    assert next(p for p in data["presets"] if p["setting_id"] == "GFST99_00")["nozzle_temp"] == [220, 270]


def test_output_is_sorted_and_deterministic(fake_checkout, tmp_path):
    out1, out2 = tmp_path / "a.json", tmp_path / "b.json"
    _run(fake_checkout, out1)
    _run(fake_checkout, out2)
    assert out1.read_text(encoding="utf-8") == out2.read_text(encoding="utf-8")
    data = json.loads(out1.read_text(encoding="utf-8"))
    assert data["presets"] == sorted(data["presets"], key=lambda p: p["name"])


def test_shipped_bambu_catalog_golden():
    data = json.loads(
        (REPO / "backend" / "app" / "data" / "filament_catalog" / "bambu.json").read_text(encoding="utf-8")
    )
    fam = {f["filament_id"]: f for f in data["families"]}
    assert fam["GFG99"]["alias"] == "Generic PETG"
    assert fam["GFA00"]["alias"] == "Bambu PLA Basic"
    preset = next(p for p in data["presets"] if p["setting_id"] == "GFSG99_00")
    assert preset["filament_id"] == "GFG99"
    assert "Bambu Lab A1 mini 0.4 nozzle" in preset["compatible_printers"]
    # 2026-08-22 cross-validation: the live Bambu cloud public listing carried
    # exactly 1928 filament rows at v02.08.02.61 — the distilled count matched it.
    # v02.09.02.62 (2026-12-03) adds 320 presets, almost all for H3C and P3C, and
    # drops one (Bambu PLA Glow @BBL X2D 0.2 nozzle). A count change means a
    # re-distill: pin the new count here only together with that catalog.
    assert len(data["presets"]) == 2247


def test_shipped_orca_catalog_golden():
    data = json.loads(
        (REPO / "backend" / "app" / "data" / "filament_catalog" / "orca.json").read_text(encoding="utf-8")
    )
    fam = {f["filament_id"]: f for f in data["families"]}
    assert fam["GFG99"]["alias"] == "Generic PETG"
    # The name Orca-cloud children put into `inherits` must exist as a preset:
    assert any(p["name"] == "Generic PETG @BBL A1M" for p in data["presets"])
    # v2.5.4 (2026-12-18, the sidecar's Orca): Orca 2.5 moved the third-party
    # BBL filaments to OrcaFilamentLibrary with Orca ids of their own; only the
    # ones its table maps to a Bambu id are families (one preset today), so
    # BETA, Polymaker and the rest left the catalog. A count change means a
    # re-distill: pin the new count here only together with that catalog.
    assert data["source"]["tag"] == "v2.5.4"
    assert next(p for p in data["presets"] if p["name"] == "Fiberon PETG-ESD @BBL X1")["filament_id"] == "GFL06"
    assert "BABB00" not in fam and all(f["vendor"] != "BETA" for f in data["families"])
    assert fam["GFL00"]["alias"] == "PolyLite PLA"  # a third-party filament Bambu ships keeps its family
    assert len(data["presets"]) == 1929
