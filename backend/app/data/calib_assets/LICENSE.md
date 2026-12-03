# Calibration assets — third-party attribution

The 3MF / STL / STEP files in this directory come from
[Bambu Studio](https://github.com/bambulab/BambuStudio) at the
[`dacd78811`](https://github.com/bambulab/BambuStudio/commit/dacd78811)
snapshot, located under `resources/calib/` upstream — verbatim, except where
the table says otherwise.

These files are licensed under **AGPL-3.0** — the same license Bambu
Studio ships under.

| File | Upstream path | License |
|---|---|---|
| `pressure_advance/pa_pattern.3mf` | `resources/calib/pressure_advance/pa_pattern.3mf` | AGPL-3.0 |
| `pressure_advance/auto_pa_line_single.3mf` | `resources/calib/pressure_advance/auto_pa_line_single.3mf` | AGPL-3.0 |
| `pressure_advance/auto_pa_line_dual.3mf` | `resources/calib/pressure_advance/auto_pa_line_dual.3mf` | AGPL-3.0 |
| `pressure_advance/auto_pa_line_single_all.3mf` | `resources/calib/pressure_advance/auto_pa_line_single_all.3mf` | AGPL-3.0 |
| `pressure_advance/tower.stl` | `resources/calib/pressure_advance/tower.stl` | AGPL-3.0 |
| `pressure_advance/tower_with_seam.stl` | not Bambu Studio's file: the same model exported from [OrcaSlicer](https://github.com/SoftFever/OrcaSlicer) | AGPL-3.0 |
| `pressure_advance/pressure_advance_test.stl` | `resources/calib/pressure_advance/pressure_advance_test.stl` | AGPL-3.0 |
| `filament_flow/flowrate-test-pass1.3mf` | `resources/calib/filament_flow/flowrate-test-pass1.3mf` | AGPL-3.0 |
| `filament_flow/flowrate-test-pass2.3mf` | `resources/calib/filament_flow/flowrate-test-pass2.3mf` | AGPL-3.0 |
| `temperature_tower/temperature_tower.stl` | `resources/calib/temperature_tower/temperature_tower.stl` | AGPL-3.0 |
| `vfa/VFA.stl` | `resources/calib/vfa/VFA.stl` | AGPL-3.0 |
| `retraction/retraction_tower.stl` | `resources/calib/retraction/retraction_tower.stl` | AGPL-3.0 |
| `volumetric_speed/SpeedTestStructure.step` | `resources/calib/volumetric_speed/SpeedTestStructure.step` (one trailing space removed) | AGPL-3.0 |
| `volumetric_speed/SpeedTestStructure.stl` | derived by BamDude from the STEP above | AGPL-3.0 |
| `thumbnails/pa_tests.png` | BamDude's own picture | AGPL-3.0 (BamDude) |

Re-distribution within BamDude is consistent with AGPL-3.0 §13 (combined
work distribution): BamDude itself is AGPL-3.0, source is published at
<https://github.com/kainpl/bamdude>, and the upstream origin of each
asset is preserved in this file.

Full Bambu Studio license text: <https://github.com/bambulab/BambuStudio/blob/master/LICENSE.txt>
