"""Spec §8.5: whatever reaches the pixels or the choice of instances is pinned together with RENDERER_VERSION."""

import hashlib
from pathlib import Path

from backend.app.services.part_render_protocol import RENDERER_VERSION

ROOT = Path(__file__).resolve().parents[3]
RENDER_INPUTS = (
    "frontend/src/part-render/colour.ts",  # the colour a filament is painted in (spec §34)
    "frontend/src/part-render/entry.ts",
    "frontend/src/part-render/io.ts",
    "frontend/src/part-render/job.ts",
    "frontend/src/part-render/png.ts",
    "frontend/src/part-render/protocol.ts",
    "frontend/src/part-render/raster.ts",
    "frontend/src/part-render/select.ts",
    "frontend/src/lib/gcodeToolpath.ts",
    "frontend/src/lib/vendor/toolpathRenderer.js",
    "backend/app/services/part_render_fallback.py",
    "backend/app/services/part_render_protocol.py",
    "backend/app/part_render.py",
    # which instances a plate has and which are chosen (spec §5.4, §8.5; final review M11)
    "backend/app/services/part_names.py",
    "backend/app/services/threemf_parser_core.py",
)
# Changed a file above? Decide first whether RENDERER_VERSION goes up (spec §8.5), then re-pin with
#   python -c "from backend.tests.unit.test_renderer_inputs_digest import digest; print(digest())"
# 3: a dark filament raised to its lightness floor (spec §34). Re-pinned under 3 in E7 (2026-10-12, owner): a single
# object's bbox is found by name beside the wipe tower and proven by its first layer (spec §5.3, condition 3), so such
# plates now get `model` instead of `top_mask` -- the feature is unreleased, so no renderer-3 result exists to replace.
# Re-pinned under 3 after G04 (2026-11-19): threemf_parser_core's project-settings parse now takes the nozzle
# temperature of the printed plate's first used filament. The renderer reads only `discover_plate_objects` from that
# file, which does not reach the changed method, so no pixel moves and the version stays.
# Re-pinned under 3: G-code analysis is opt-in in the browser. The renderer uses the original
# parse path without metrics; the Bambu/Orca probe outputs match byte for byte.
# Re-pinned under 3 in G03 (2026-12-14): gcodeToolpath's ``layersByFilament`` (the 16th filament keeps its own type)
# is read by the G-code viewer only, and threemf_parser_core's filament lists now take a filament the slicer weighs
# at 0 g but marks used -- the renderer reads only ``discover_plate_objects``, which neither reaches. No pixel moves.
# Re-pinned under 3 in G01 Ф1 (2026-12-16): threemf_parser_core's ``parse_plates_from_3mf`` reads model_settings.config
# through the repair of the slicer CLI's unescaped quotes (upstream #3898). The renderer reads only ``discover_plate_objects``,
# whose sources are slice_info, the G-code header and the pick picture -- never model_settings. No pixel moves.
# Re-pinned under 3 in G01·Н (2026-12-17): threemf_parser_core's filament lists keep a component of a mix the plate
# prints even at 0 g (``plate_mix_components``). The renderer reads only ``discover_plate_objects``, which neither
# reads the filament lists nor the mixes. No pixel moves.
# Re-pinned under 3 with upstream v1.4.1 (2026-12-24): ``parse_plates_from_3mf`` can name the plates of a project only
# its settings know, for the Slice dialog. The renderer reads only ``discover_plate_objects``. No pixel moves.
# Re-pinned under 3 (2026-12-30): raster refuses a render target above ``MAX_TARGET_SIDE`` as memory_limit before it
# allocates. A production render is a quarter of that side, so no pixel moves.
PINNED = {3: "5413c221edf922b1a1222e04139cf29ff572dfe98260e9a7c4eac182e7cc72e7"}


def digest() -> str:
    h = hashlib.sha256()
    for rel in RENDER_INPUTS:
        h.update(rel.encode() + b"\0")
        h.update((ROOT / rel).read_bytes().replace(b"\r\n", b"\n") + b"\0")  # the same on a Windows checkout
    return h.hexdigest()


def test_the_render_inputs_are_pinned_with_their_version():
    assert digest() == PINNED[RENDERER_VERSION], "render inputs changed: decide on RENDERER_VERSION, then re-pin"
