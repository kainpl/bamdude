"""Orchestrator for the Filament Calibration wizard (m062 / Plan 1).

Two main paths:
    AUTO (X1 / X1E / H2D Pro with lidar): MQTT extrusion_cali mode=0,
        printer prints + scans + pushes back results via
        extrusion_cali_get_result. UI drains state.extrusion_cali_results.
    MANUAL (all): copy 3MF asset from data/calib_assets/ → enqueue through
        background_dispatch as an is_calibration=True PrintQueueItem.

Save flow auto-binds to the AMS slot via extrusion_cali_sel so subsequent
prints (BamDude / BS / printer screen) use the new value. Dispatch hook
re-sels before each non-cali print as belt-and-suspenders sync.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.database import async_session
from backend.app.core.websocket import ws_manager
from backend.app.models.calibration_session import CalibrationSession
from backend.app.models.filament_calibration import FilamentCalibration
from backend.app.services import swap_compatibility
from backend.app.services.calibration_constants import (
    CaliMethod,
    CaliMode,
    NozzleVolumeType,
    compute_flow_ratio_coarse,
    compute_flow_ratio_fine,
    compute_pa_k,
    generate_nozzle_id,
)
from backend.app.services.calibration_mode_registry import ModeState, get_mode_state
from backend.app.services.printer_manager import printer_manager

logger = logging.getLogger(__name__)

ASSET_ROOT = Path(__file__).resolve().parent.parent / "data" / "calib_assets"


class SlicerSidecarRequiredError(Exception):
    """Raised when a calibration mode needs slicing but no sidecar pipeline
    is wired up yet (Wave 2 placeholder). Routes translate this to 409 with
    error_code='slicer_sidecar_required' so the UI can show the right
    "Configure slicer API in Settings" hint."""


class CalibModeNotImplementedError(Exception):
    """Raised when ``start_calibration`` is asked to run a mode whose
    ``MODE_STATE`` entry is ``DISABLED``. Routes translate this to 409 with
    error_code='mode_not_implemented' so the UI keeps its grayed row in
    sync — the frontend already gates the click, this is the server-side
    belt-and-suspenders for API callers."""


# Tower modes are print-and-eyeball — no slicer-applied result, so the
# dispatch on-complete handler flips the session straight to "saved"
# instead of "awaiting_user_input". The operator may still record a
# measured result afterwards: the finish-page calculator posts it back
# through ``submit_manual_result`` → ``save_tower_result``, which writes an
# inert ``filament_calibration`` row (``is_active=False``, no MQTT) as a
# farm record.
TOWER_MODES = frozenset(
    {
        CaliMode.TEMP_TOWER,
        CaliMode.VOL_SPEED_TOWER,
        CaliMode.VFA_TOWER,
        CaliMode.RETRACTION_TOWER,
    }
)


def is_tower_mode(cali_mode: str | CaliMode) -> bool:
    if isinstance(cali_mode, str):
        try:
            cali_mode = CaliMode(cali_mode)
        except ValueError:
            return False
    return cali_mode in TOWER_MODES


async def broadcast_calibration_event(*, printer_id: int, event: str, payload: dict | None = None) -> None:
    """Wrap ws_manager.broadcast with a ``calibration.<event>`` envelope.

    Frontend ``useWebSocket`` routes ``calibration.*`` messages to a
    CustomEvent + TanStack Query invalidation; the wizard hook listens
    for ``calibration-event`` and advances its step machine. Emission is
    best-effort — never break the persistence path on WS failure.
    """
    try:
        await ws_manager.broadcast(
            {
                "type": f"calibration.{event}",
                "printer_id": printer_id,
                "data": payload or {},
            }
        )
    except Exception:
        pass


# Calibration asset map — real Bambu Studio filenames mirrored under
# ``backend/app/data/calib_assets/``. Each entry: (relative_path, kind).
# Every manual mode in BS — including PA Pattern, PA Tower, Flow Rate,
# Auto PA — loads its geometry as a scaffold then runs full slicing with
# the active filament profile (custom per-object overrides + per-mode
# g-code injection). None of these ship as ready-to-print 3MFs.
_MODE_TO_ASSET: dict[CaliMode, tuple[str, str]] = {
    CaliMode.PA_PATTERN: ("pressure_advance/pa_pattern.3mf", "3mf"),
    # PA Line reuses the PA Pattern scaffold (cube placeholder + 4 layer
    # boundaries). The pattern itself is emitted as ``custom_gcode`` on
    # the first layer; the underlying mesh just gives the slicer a layer
    # to inject against. BS's ``pressure_advance_test.stl`` is a flat
    # 68×14×0.2 mm sheet whose centre would overlap our pattern row
    # stack — easier to share the cube scaffold and position it in a
    # corner via ``build_transform_translate`` (mirrors what we do for
    # PA Pattern's cube).
    CaliMode.PA_LINE: ("pressure_advance/pa_pattern.3mf", "3mf"),
    CaliMode.PA_TOWER: ("pressure_advance/tower_with_seam.stl", "stl"),
    CaliMode.TEMP_TOWER: ("temperature_tower/temperature_tower.stl", "stl"),
    CaliMode.VFA_TOWER: ("vfa/VFA.stl", "stl"),
    CaliMode.RETRACTION_TOWER: ("retraction/retraction_tower.stl", "stl"),
    CaliMode.VOL_SPEED_TOWER: ("volumetric_speed/SpeedTestStructure.step", "step"),
}


@dataclass(frozen=True)
class CalibAsset:
    """Scaffold geometry for one calibration mode — slicing is applied at
    enqueue time (Wave 2 slicer-sidecar pipeline)."""

    path: Path
    kind: str  # "3mf" | "stl" | "step"


def resolve_asset(cali_mode: CaliMode, *, extruder_count: int = 1, pass_n: int = 1) -> CalibAsset:
    """Map cali_mode → ``CalibAsset`` pointing at the BS-mirrored geometry.

    ``extruder_count`` switches AUTO_PA_LINE between BS's single / dual
    versions. ``pass_n`` picks Flow Rate pass 1 (coarse, 9-block) vs
    pass 2 (fine, 7-block). All other modes ignore both.
    """
    if cali_mode == CaliMode.AUTO_PA_LINE:
        fname = "auto_pa_line_dual.3mf" if extruder_count >= 2 else "auto_pa_line_single.3mf"
        return CalibAsset(ASSET_ROOT / "pressure_advance" / fname, "3mf")
    if cali_mode == CaliMode.FLOW_RATE:
        fname = "flowrate-test-pass2.3mf" if pass_n == 2 else "flowrate-test-pass1.3mf"
        return CalibAsset(ASSET_ROOT / "filament_flow" / fname, "3mf")

    if cali_mode == CaliMode.VOL_SPEED_TOWER:
        # Prefer a pre-converted STL when one is shipped — trimesh's STEP
        # loader needs the optional ``cascadio`` CAD backend, which slim
        # deployments don't have. The STEP stays as the source-of-truth
        # fallback (used when the STL hasn't been generated).
        stl_path = ASSET_ROOT / "volumetric_speed" / "SpeedTestStructure.stl"
        if stl_path.exists():
            return CalibAsset(stl_path, "stl")
        return CalibAsset(ASSET_ROOT / "volumetric_speed" / "SpeedTestStructure.step", "step")

    mapping = _MODE_TO_ASSET.get(cali_mode)
    if mapping is None:
        raise ValueError(f"No asset mapping for cali_mode: {cali_mode}")
    rel_path, kind = mapping
    return CalibAsset(ASSET_ROOT / rel_path, kind)


@dataclass
class CalibFilamentInput:
    """Per-filament input to start_calibration. Survives the API hop via
    backend.app.schemas.filament_calibration.CalibFilamentIn → service.
    """

    ams_id: int
    slot_id: int
    tray_id: int
    filament_id: str
    filament_setting_id: str | None
    bed_temp: int
    nozzle_temp: int
    max_volumetric_speed: float
    flow_rate: float = 0.98
    extruder_id_override: int | None = None


@dataclass
class ResultPayload:
    """Internal save_result input — what the persistence layer writes."""

    pa_k_value: float | None = None
    pa_n_coef: float | None = None
    flow_ratio: float | None = None
    confidence: int | None = None
    cali_idx: int | None = None
    source: str = "manual"
    name: str = ""


@dataclass
class ManualResultOut:
    """Return shape of submit_manual_result."""

    saved_rows: list[FilamentCalibration] = field(default_factory=list)
    next_session_id: int | None = None


async def _persist_calibration_slice_to_library(
    *,
    content: bytes,
    filename: str,
    user_id: int | None,
    print_time_seconds: int | None,
    filament_used_g: float | None,
    filament_used_mm: float | None,
) -> int:
    """Save a sliced calibration .gcode.3mf as a LibraryFile row.

    Production-mode calibration flow doesn't surface this file in the
    library listing (it's an internal artefact), but the dispatcher
    pipeline keys on ``PrintQueueItem.library_file_id`` so we need a
    real LibraryFile row anyway. The file is written under the same
    library-files dir as user uploads; the file manager's
    ``source_type=sliced`` badge correctly tags it. A future cleanup
    pass can sweep ``source_type=sliced`` files older than N days
    whose owning calibration session is closed.

    Returns the new ``LibraryFile.id``.
    """
    from backend.app.api.routes.library import (
        _publish_prepared_thumbnail,
        _write_upload,
        get_library_files_dir,
        to_relative_path,
    )
    from backend.app.models.library import LibraryFile
    from backend.app.services.library_file_runtime import (
        ensure_library_file_service_ready,
        get_library_file_runtime,
        upload_writes,
    )
    from backend.app.services.library_helpers import skip_objects_supported_from_metadata, sync_system_tags
    from backend.app.services.library_ingest import LibraryReadAccess, find_reusable_row

    unique_name = f"{uuid.uuid4().hex}.gcode.3mf"
    out_path = (
        get_library_files_dir() / unique_name
    )  # SEC-PATH-OK: unique_name = uuid4().hex + a fixed .gcode.3mf suffix (server-generated)
    # A write into library storage, owned until its thread ends, as every upload's: a restore
    # drains it or refuses it (UploadWritesClosed, which the calibration routes answer 503, as
    # the library answers an upload). A service that cannot read it refuses first: a file written for a
    # failing prepare would stay in storage, one more on every retry.
    ensure_library_file_service_ready()
    await upload_writes.run(_write_upload, out_path, content)
    prepared = await get_library_file_runtime().prepare(out_path, root=out_path.parent, filename=filename)
    thumbnail_path = await _publish_prepared_thumbnail(prepared)

    metadata: dict = {**prepared.metadata, "calibration_internal": True}
    if print_time_seconds is not None:
        metadata["print_time_seconds"] = print_time_seconds
    if filament_used_g is not None:
        metadata["filament_used_g"] = filament_used_g
    if filament_used_mm is not None:
        metadata["filament_used_mm"] = filament_used_mm

    content_hash = prepared.digest

    new_file = LibraryFile(
        folder_id=None,
        filename=filename,
        file_path=to_relative_path(out_path),
        file_type="gcode",
        skip_objects_supported=skip_objects_supported_from_metadata(metadata),
        file_size=len(content),
        file_hash=content_hash,
        thumbnail_path=thumbnail_path,
        file_metadata=metadata,
        source_type="sliced",
        created_by_id=user_id,
    )
    # A canned calibration slice is ours: no swap sequence, whatever its name says.
    swap_compatibility.declare_ingest(new_file, False, origin="generated")
    async with async_session() as db:
        # These are BamDude's own canned assets, sliced from a fixed source with
        # fixed settings — running the same calibration twice produces the same
        # bytes every time, so this path duplicates readily. There is no
        # ``restored`` branch to write: a match means the asset is already here.
        reusable = await find_reusable_row(db, content_hash=content_hash, access=LibraryReadAccess("all"))
        if reusable is not None and reusable[1]:
            out_path.unlink(missing_ok=True)
            return reusable[0].id

        db.add(new_file)
        await db.flush()
        await sync_system_tags(db, new_file)
        await db.commit()
        await db.refresh(new_file)
        return new_file.id


def effective_bed_type(spec: dict | None, top_level: str | None) -> str | None:
    """The bed plate a calibration slices with (spec slicing-setup r5 §8.2).

    The per-mode ``spec`` may carry its own ``bed_type``; when it is set it is
    THE plate — the builder pins it into the 3MF's ``curr_bed_type`` and the CLI
    gets the same value, so the two never disagree. Missing, ``None`` or ``""``
    falls back to the request's top-level plate (already validated as a
    ``BedType``). Any other nested value must be one of the six plates.
    """
    from fastapi import HTTPException

    from backend.app.schemas.slicer import BED_TYPES

    nested = (spec or {}).get("bed_type")
    if nested is None or nested == "":
        return top_level
    if not isinstance(nested, str) or nested not in BED_TYPES:
        raise HTTPException(status_code=422, detail="Unknown bed plate")
    return nested


def _hydrate_preset_ref(value):
    """Turn a PresetRef-shaped dict / Pydantic model back into a PresetRef.

    Stored as JSON inside ``CalibrationSession.dispatch_args_json`` for
    Flow Rate's stage-2 re-dispatch; when invoked from a fresh
    ``start_calibration`` call the value is already a Pydantic model
    (returned by the route's StartSessionIn validator) and passes through.
    """
    if value is None:
        return None
    from backend.app.schemas.slicer import PresetRef

    if isinstance(value, PresetRef):
        return value
    if isinstance(value, dict):
        return PresetRef(**value)
    return value


def _flow_rate_baseline_from_session(session) -> float:
    """Operator's filament_flow_ratio captured at session start.

    Flow Rate's coarse save formula is ``baseline * (100 + mod) / 100``;
    ``baseline`` must be the same value the test 3MF physically printed
    at — i.e. the filament preset's flow_ratio active when the session
    started. We stash it into ``filaments_json[0]['flow_rate']`` at
    start_calibration. Falls back to 1.0 if the row is missing the key
    (older sessions, manual API callers), with a logged warning so the
    operator can spot it.
    """
    try:
        filaments = json.loads(session.filaments_json) if session.filaments_json else []
    except (ValueError, TypeError):
        filaments = []
    if filaments and isinstance(filaments[0], dict):
        v = filaments[0].get("flow_rate")
        if isinstance(v, (int, float)) and v > 0:
            return float(v)
    logger.warning(
        "flow_rate: session %s has no baseline flow_rate; falling back to 1.0 (saved result may not match the printed test)",
        getattr(session, "id", "?"),
    )
    return 1.0


class CalibrationService:
    """Stateless orchestrator — all state lives in DB + PrinterState.

    All methods take an explicit AsyncSession to play nice with FastAPI's
    request-scoped DI. printer_manager.get_client() resolves the live MQTT
    handle.
    """

    async def _run_calibration_print(
        self,
        *,
        db: AsyncSession,
        printer_id: int,
        cali_mode: CaliMode,
        method: CaliMethod,
        nozzle_diameter: float,
        nozzle_volume_type: str,
        extruder_id: int,
        filaments_payload: list[dict],
        ams_id: int,
        slot_id: int,
        tray_id: int,
        user_id: int | None,
        user,  # User | None — preset_resolver's cloud-permission gate
        dispatch_args: dict,
        pass_n: int = 1,
        baseline_flow_ratio: float | None = None,
        sequence_id: str | None = None,
        stage: int = 1,
        parent_session_id: int | None = None,
        coarse_ratio: float | None = None,
    ) -> CalibrationSession:
        """Slice the per-mode calibration 3MF, FTP it as a ``LibraryFile``,
        create the ``CalibrationSession`` row, and enqueue the print.

        Single helper for the MANUAL slice + FTP + enqueue path — used by
        :meth:`start_calibration` for stage-1 dispatch and by
        :meth:`_start_flow_rate_stage2` for Flow Rate's pass-2 dispatch.
        ``dispatch_args`` is the JSON-serialisable snapshot of the wizard
        args (presets, bed_type, slicer, spec, print_options,
        swap_macros); it is persisted on the session row so a future
        stage-2 re-dispatch can re-run this method against the same
        configuration.

        For Flow Rate stage 2, ``pass_n=2`` selects ``flowrate-test-pass2.3mf``
        via :func:`resolve_asset`, and ``baseline_flow_ratio`` (= parent
        session's ``coarse_ratio``) is applied as a filament-side
        override so the fine blocks centre on the coarse pick instead of
        the filament preset's stored value.
        """
        from backend.app.services import background_dispatch  # late import to dodge cycle
        from backend.app.services.slicer_routing import any_sidecar_online, resolve_slicer

        if not await any_sidecar_online(db):
            raise SlicerSidecarRequiredError(
                "Manual calibration needs a slicer that is ready: turn on server-side slicing in "
                "Settings → Slicing and set up OrcaSlicer or Bambu Studio there."
            )

        # Unpack the dispatch args. They are already deserialised Pydantic
        # models when invoked from `start_calibration` (the route layer
        # built them); when invoked from `_start_flow_rate_stage2` they
        # were stored as plain JSON dicts and need re-hydration here.
        spec = dispatch_args.get("spec") or {}
        printer_preset = _hydrate_preset_ref(dispatch_args.get("printer_preset"))
        process_preset = _hydrate_preset_ref(dispatch_args.get("process_preset"))
        filament_presets = [
            r for r in (_hydrate_preset_ref(x) for x in (dispatch_args.get("filament_presets") or [])) if r is not None
        ]
        slicer = dispatch_args.get("slicer")
        bed_type = dispatch_args.get("bed_type")
        print_options = dispatch_args.get("print_options")
        swap_macros = dispatch_args.get("swap_macros")

        # Preset-selection contract: the full PresetRef
        # triplet must be present. The route's StartSessionIn validator
        # already enforces this for non-AUTO methods, but re-check at the
        # service level too so direct internal callers don't slip past.
        if printer_preset is None or process_preset is None or not filament_presets:
            raise ValueError("Manual calibration needs all of 'printer_preset' + 'process_preset' + 'filament_presets'")

        # The slicer is resolved BEFORE anything is built: the plate is checked
        # against it, and the builder's slicer-specific overrides (PA Tower's
        # brim) read the slicer that will actually slice.
        from backend.app.services.slicer_routing import installed_refusal, refuse_bed_type_for_slicer

        effective = effective_bed_type(spec, bed_type)
        target = await resolve_slicer(db, slicer_override=slicer)
        kind = target.kind
        refuse_bed_type_for_slicer(effective, kind)
        if target.base_url is None:
            if target.source == "installed":
                raise SlicerSidecarRequiredError(installed_refusal(kind, target.state))
            raise SlicerSidecarRequiredError("No slicer is ready")

        spec_with_bed = dict(spec or {})
        if effective:
            spec_with_bed["bed_type"] = effective
        if kind:
            spec_with_bed["slicer"] = kind
        # Stored for the fine pass: the plate it re-slices with is this one.
        dispatch_args = {**dispatch_args, "bed_type": effective}

        from backend.app.services.calib_3mf_builder import build_calibration_3mf
        from backend.app.services.preset_resolver import resolve_preset_ref

        # PA Line and Vol Speed Tower both need the printer's real
        # bed size — PA Line centres its pattern on the plate, Vol
        # Speed X-fits the tower to bed width. Resolve the printer
        # preset once here and pass the bbox via spec; the JSON is
        # reused below so the sidecar block doesn't pay for a second
        # resolve.
        pre_resolved_printer_json: str | None = None
        if cali_mode in (CaliMode.PA_LINE, CaliMode.VOL_SPEED_TOWER):
            from backend.app.models.printer import Printer as PrinterModel
            from backend.app.services.calib_pa_line import (
                bed_bbox_for_model,
                parse_bed_bbox_from_printer_json,
            )

            bed_bbox: tuple[float, float, float, float] | None = None
            if printer_preset is not None:
                pre_resolved_printer_json = await resolve_preset_ref(db, user, printer_preset, "printer")
                bed_bbox = parse_bed_bbox_from_printer_json(pre_resolved_printer_json)
            if bed_bbox is None:
                printer_row = await db.get(PrinterModel, printer_id)
                bed_bbox = bed_bbox_for_model(printer_row.model if printer_row else None)
            if bed_bbox is not None:
                origin_x, origin_y, size_x, size_y = bed_bbox
                spec_with_bed.setdefault("bed_origin_x", origin_x)
                spec_with_bed.setdefault("bed_origin_y", origin_y)
                spec_with_bed.setdefault("bed_size_x", size_x)
                spec_with_bed.setdefault("bed_size_y", size_y)

        # Studio's newer automatic PA builds its template only once the presets
        # are read (``calib_auto_pa_line``): the object speeds come from them.
        # Every 3MF this method builds or rewrites is a whole zip: in a thread.
        auto_pa = cali_mode == CaliMode.AUTO_PA_LINE
        try:
            bake_bytes = (
                b""
                if auto_pa
                else await asyncio.to_thread(
                    build_calibration_3mf,
                    cali_mode=cali_mode,
                    spec=spec_with_bed,
                    extruder_count=1,
                    pass_n=pass_n,
                )
            )
        except NotImplementedError as exc:
            raise CalibModeNotImplementedError(
                f"Calibration builder not registered for '{cali_mode.value}': {exc}"
            ) from exc
        # A direct rack (H3C, P3C): the calibration is pinned to the hotend its tray
        # leads to (Studio's ``init_multi_extruder_params_for_cali``) — the tray still
        # decides the PrintTool, and the hotend's spec was checked at the start.
        pinned = filaments_payload[0] if filaments_payload else {}
        if pinned.get("nozzle_pos") is not None and not auto_pa:
            from backend.app.services.calib_3mf_writer import pin_direct_rack_nozzle

            bake_bytes = await asyncio.to_thread(
                pin_direct_rack_nozzle,
                bake_bytes,
                addr=int(pinned["nozzle_pos"]) - 0x10,
                volume_type=nozzle_volume_type,
            )

        from backend.app.services.slicer_api import (
            SlicerApiError,
            SlicerApiUnavailableError,
            SlicerCliRefusal,
            SlicerInputError,
            get_stall_timeout_seconds,
        )

        model_filename = f"calibration_{cali_mode.value}.3mf"
        try:
            async with target.service(timeout_seconds=await get_stall_timeout_seconds(db)) as svc:
                printer_json = pre_resolved_printer_json or await resolve_preset_ref(
                    db, user, printer_preset, "printer"
                )
                process_json = await resolve_preset_ref(db, user, process_preset, "process")
                filament_jsons = [await resolve_preset_ref(db, user, ref, "filament") for ref in filament_presets]
                from backend.app.services.calib_preset_overrides import (
                    apply_flow_rate_filament_overrides,
                    apply_flow_rate_process_overrides,
                    apply_pa_line_filament_overrides,
                    apply_pa_line_printer_overrides,
                    apply_pa_line_process_overrides,
                    apply_pa_pattern_filament_overrides,
                    apply_pa_pattern_printer_overrides,
                    apply_pa_pattern_process_overrides,
                    apply_pa_tower_filament_overrides,
                    apply_pa_tower_process_overrides,
                    apply_retraction_printer_overrides,
                    apply_retraction_process_overrides,
                    apply_temp_filament_overrides,
                    apply_temp_printer_overrides,
                    apply_temp_process_overrides,
                    apply_vfa_filament_overrides,
                    apply_vfa_printer_overrides,
                    apply_vfa_process_overrides,
                    apply_vol_speed_filament_overrides,
                    apply_vol_speed_printer_overrides,
                    apply_vol_speed_process_overrides,
                )

                if cali_mode == CaliMode.PA_PATTERN:
                    process_json = apply_pa_pattern_process_overrides(process_json, nozzle_diameter=nozzle_diameter)
                    printer_json = apply_pa_pattern_printer_overrides(printer_json)
                    filament_jsons = [apply_pa_pattern_filament_overrides(f) for f in filament_jsons]
                elif cali_mode == CaliMode.PA_TOWER:
                    process_json = apply_pa_tower_process_overrides(process_json)
                    filament_jsons = [apply_pa_tower_filament_overrides(f) for f in filament_jsons]
                elif cali_mode == CaliMode.PA_LINE:
                    process_json = apply_pa_line_process_overrides(process_json, nozzle_diameter=nozzle_diameter)
                    printer_json = apply_pa_line_printer_overrides(printer_json)
                    filament_jsons = [apply_pa_line_filament_overrides(f) for f in filament_jsons]
                elif cali_mode == CaliMode.VOL_SPEED_TOWER:
                    process_json = apply_vol_speed_process_overrides(process_json)
                    printer_json = apply_vol_speed_printer_overrides(printer_json, nozzle_diameter=nozzle_diameter)
                    filament_jsons = [apply_vol_speed_filament_overrides(f) for f in filament_jsons]
                elif cali_mode == CaliMode.VFA_TOWER:
                    process_json = apply_vfa_process_overrides(process_json)
                    printer_json = apply_vfa_printer_overrides(printer_json)
                    filament_jsons = [apply_vfa_filament_overrides(f) for f in filament_jsons]
                elif cali_mode == CaliMode.TEMP_TOWER:
                    process_json = apply_temp_process_overrides(process_json)
                    printer_json = apply_temp_printer_overrides(printer_json)
                    _temp_start = int(round(float(spec_with_bed.get("start", 0))))
                    filament_jsons = [apply_temp_filament_overrides(f, start_temp=_temp_start) for f in filament_jsons]
                elif cali_mode == CaliMode.RETRACTION_TOWER:
                    process_json = apply_retraction_process_overrides(process_json)
                    printer_json = apply_retraction_printer_overrides(printer_json)
                elif auto_pa:
                    bake_bytes, process_json = await _bake_auto_pa_line(
                        db=db,
                        svc=svc,
                        printer_id=printer_id,
                        printer_json=printer_json,
                        process_json=process_json,
                        filament_jsons=filament_jsons,
                        filaments_payload=filaments_payload,
                        nozzle_diameter=nozzle_diameter,
                        nozzle_volume_type=nozzle_volume_type,
                        bed_type=effective,
                    )
                elif cali_mode == CaliMode.FLOW_RATE:
                    process_json = apply_flow_rate_process_overrides(process_json, nozzle_diameter=nozzle_diameter)
                    if baseline_flow_ratio is not None and baseline_flow_ratio > 0:
                        filament_jsons = [
                            apply_flow_rate_filament_overrides(f, baseline_ratio=baseline_flow_ratio)
                            for f in filament_jsons
                        ]

                slice_result = await svc.slice_with_profiles(
                    model_bytes=bake_bytes,
                    model_filename=model_filename,
                    printer_profile_json=printer_json,
                    process_profile_json=process_json,
                    filament_profile_jsons=filament_jsons,
                    export_3mf=True,
                    bed_type=effective,
                )
        except SlicerCliRefusal as exc:
            # Our sentence for the CLI's number, as it is: a frame around it would
            # nest two levels, and the boundary translates one.
            raise ValueError(str(exc)) from exc
        except (SlicerInputError, SlicerApiUnavailableError, SlicerApiError) as exc:
            raise ValueError(f"The slicer failed on the calibration slice: {exc}") from exc

        sliced_content = await asyncio.to_thread(
            _finish_calibration_slice,
            slice_result.content,
            cali_mode=cali_mode,
            spec=spec_with_bed,
            nozzle_diameter=nozzle_diameter,
        )

        library_file_id = await _persist_calibration_slice_to_library(
            content=sliced_content,
            filename=f"calibration_{cali_mode.value}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.gcode.3mf",
            user_id=user_id,
            print_time_seconds=slice_result.print_time_seconds,
            filament_used_g=slice_result.filament_used_g,
            filament_used_mm=slice_result.filament_used_mm,
        )

        # Order-of-creation matters: scheduler polls the queue and may
        # pick up the item between INSERT and any post-INSERT update.
        # Create the session row FIRST (with print_queue_item_id NULL),
        # then enqueue with calibration_session_id set, then patch
        # session.print_queue_item_id.
        session = CalibrationSession(
            printer_id=printer_id,
            user_id=user_id,
            cali_mode=cali_mode.value,
            method=method.value,
            nozzle_diameter=nozzle_diameter,
            nozzle_volume_type=nozzle_volume_type,
            extruder_id=extruder_id,
            filaments_json=json.dumps(filaments_payload),
            status="running",
            mqtt_sequence_id=sequence_id,
            stage=stage,
            parent_session_id=parent_session_id,
            coarse_ratio=coarse_ratio,
            dispatch_args_json=json.dumps(dispatch_args, default=str),
            print_queue_item_id=None,
        )
        db.add(session)
        await db.commit()
        await db.refresh(session)

        if auto_pa:
            # Studio's calibration send (``CalibUtils::send_to_print`` → ``set_print_config``,
            # captured off an X2D): bed levelling, flow calibration and first-layer
            # inspection on, nozzle offset calibration auto where supported, no timelapse.
            # The trays go in the order the filaments were numbered (model index).
            print_options = {
                **(print_options or {}),
                "bed_levelling": "on",
                "flow_cali": "on",
                "layer_inspect": True,
                "timelapse": False,
                "nozzle_offset_cali": "auto",
            }
            ordered = sorted(filaments_payload, key=lambda fp: fp.get("model_index", 0))
            tray_ids = [int(fp["tray_id"]) for fp in ordered]
        else:
            tray_ids = None
        await background_dispatch.enqueue_calibration_print(
            printer_id=printer_id,
            asset_path="",  # legacy field, library_file_id is the truth
            cali_mode=cali_mode.value,
            user_id=user_id,
            ams_id=ams_id,
            slot_id=slot_id,
            tray_id=tray_id,
            tray_ids=tray_ids,
            library_file_id=library_file_id,
            print_options=print_options,
            swap_macros=swap_macros,
            calibration_session_id=session.id,
        )
        if auto_pa:
            # The run ends as a print; its result is asked for once it finishes
            # (``reconcile_session_status``), as Studio's calibration page does.
            client = printer_manager.get_client(printer_id)
            if client is not None:
                client.state.extrusion_cali_kind = "pa"
                client.state.extrusion_cali_nozzle = str(nozzle_diameter)
                client.state.extrusion_cali_status = "printing"
                client.state.extrusion_cali_results = []

        # The session's link to the job and the queue's counters were written with the job, in its lane
        # transaction (G03 B, A7/F5); this session reads them back.
        await db.refresh(session)
        return session

    async def start_calibration(
        self,
        *,
        db: AsyncSession,
        printer_id: int,
        cali_mode: CaliMode,
        method: CaliMethod,
        nozzle_diameter: float,
        nozzle_volume_type: str,
        extruder_id: int,
        filaments: list[CalibFilamentInput],
        user_id: int | None,
        user=None,  # User | None — needed for preset_resolver's cloud-permission gate
        spec=None,  # dict | None — per-mode opaque spec (PA Tower start/end/step)
        printer_preset=None,  # PresetRef | None — manual-path triplet
        process_preset=None,  # PresetRef | None
        filament_presets=None,  # list[PresetRef] | None
        slicer=None,  # Literal["orcaslicer","bambu_studio"] | None
        bed_type=None,  # Literal[...] | None
        print_options: dict | None = None,  # CalibPrintOptionsIn dict from route
        swap_macros: dict | None = None,  # CalibSwapMacrosIn dict from route
        allow_full_pa_history: bool = False,  # manual PA Line / Pattern: the answer to ``pa_history_full``
    ) -> CalibrationSession:
        # Per-mode lifecycle gate (calibration_mode_registry): DISABLED rejects outright.
        state = get_mode_state(cali_mode)
        if state == ModeState.DISABLED:
            raise CalibModeNotImplementedError(
                f"Calibration mode '{cali_mode.value}' is not implemented in this build yet."
            )

        # A direct-connected rack (H3C, P3C): a calibration — the automatic flow
        # one over MQTT, the manual ones as prints — runs on the hotend each tray
        # leads to; that hotend's spec is asked here, before a session exists, and
        # a print's again at dispatch (``filament_preflight``). The hotend is kept
        # on the session (``nozzle_pos`` / ``nozzle_sn``) for the save.
        from backend.app.services import direct_rack_gate
        from backend.app.services.printer_manager import tray_layout_of

        rack_layout = tray_layout_of(printer_id, printer_manager)
        if rack_layout.direct_rack:
            from backend.app.services.filament_routing import calibration_hotend_refusal

            rack_snapshot = printer_manager.get_feed_snapshot(printer_id)
            for f in filaments:
                code = calibration_hotend_refusal(
                    rack_snapshot,
                    rack_layout.global_tray_id(f.ams_id, f.slot_id),
                    nozzle_diameter,
                    nozzle_volume_type,
                )
                if code is not None:
                    raise direct_rack_gate.DirectRackRefused(code)

        # Concurrent guard — one active session per printer
        existing = (
            await db.execute(
                select(CalibrationSession).where(
                    CalibrationSession.printer_id == printer_id,
                    CalibrationSession.status.in_(["running", "awaiting_user_input"]),
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise ValueError(f"active_session_exists:{existing.id}")

        client = printer_manager.get_client(printer_id)
        if not client or not client.state.connected:
            raise ValueError("Printer not online")

        pa_method: str | None = None
        if method == CaliMethod.AUTO and cali_mode == CaliMode.AUTO_PA_LINE:
            # Bambu Studio's method for this printer and its own checks before an
            # automatic Flow Dynamics run, in its order (``auto_pa_gate``). A
            # printer advertising ``fun`` bit 40 gets Studio's newer method — a
            # sliced print it measures — never the classic ``extrusion_cali``.
            from backend.app.services import auto_pa_gate
            from backend.app.utils.printer_models import is_dual_nozzle_model

            model = getattr(client, "model", None)
            pa_method = auto_pa_gate.auto_pa_method(client.state, model)
            if pa_method is None:
                raise auto_pa_gate.AutoPaRefused("auto_pa_not_supported")
            if pa_method == "new_auto":
                if auto_pa_gate.new_auto_unsupported_layout(model, rack_layout.direct_rack):
                    raise auto_pa_gate.AutoPaRefused("auto_pa_new_method")
                if not (
                    printer_preset is not None
                    and process_preset is not None
                    and filament_presets
                    and len(filament_presets) == len(filaments)
                ):
                    raise auto_pa_gate.AutoPaRefused("auto_pa_presets_required")
            default_extruder = extruder_id
            auto_pa_gate.check_auto_pa_start(
                state=client.state,
                model=model,
                extruder_count=2 if is_dual_nozzle_model(model) else 1,
                nozzle_diameter=nozzle_diameter,
                nozzle_volume_type=nozzle_volume_type,
                filaments=[
                    {
                        "filament_id": f.filament_id,
                        "extruder_id": f.extruder_id_override
                        if f.extruder_id_override is not None
                        else default_extruder,
                    }
                    for f in filaments
                ],
                direct_rack=rack_layout.direct_rack,
            )
        elif method == CaliMethod.MANUAL and cali_mode in (CaliMode.PA_LINE, CaliMode.PA_PATTERN):
            # Studio's 16-results question lives in its MANUAL pressure-advance
            # branch (PA Line, PA Pattern) — outside the X1 series.
            from backend.app.services import auto_pa_gate

            auto_pa_gate.check_pa_history_room(
                state=client.state,
                model=getattr(client, "model", None),
                nozzle_diameter=nozzle_diameter,
                allow_full=allow_full_pa_history,
            )

        # Build BS-shape filaments payload — used for both AUTO and MANUAL
        nozzle_id = generate_nozzle_id(NozzleVolumeType(nozzle_volume_type), nozzle_diameter)
        filaments_payload = [
            {
                "tray_id": f.tray_id,
                "extruder_id": f.extruder_id_override if f.extruder_id_override is not None else extruder_id,
                "bed_temp": f.bed_temp,
                "filament_id": f.filament_id,
                "setting_id": f.filament_setting_id or "",
                "nozzle_temp": f.nozzle_temp,
                "ams_id": f.ams_id,
                "slot_id": f.slot_id,
                "nozzle_id": nozzle_id,
                "nozzle_diameter": str(nozzle_diameter),
                "max_volumetric_speed": str(f.max_volumetric_speed),
                # The operator's current filament_flow_ratio at session start —
                # Flow Rate's coarse-stage save baselines off this so the
                # recorded result matches what physically printed (BS-faithful;
                # see CalibrationWizardSavePage.cpp:1668).
                "flow_rate": f.flow_rate,
                # A direct rack: the hotend the tray leads to (BS ``nozzle_pos_id`` /
                # ``nozzle_sn`` of the rack row), re-resolved by serial at the save.
                **_rack_hotend_of(client, rack_layout, f.ams_id, f.slot_id),
            }
            for f in filaments
        ]

        if pa_method == "new_auto":
            from backend.app.services.auto_pa_gate import new_auto_model_index
            from backend.app.utils.printer_models import is_dual_nozzle_model

            extruder_count = 2 if is_dual_nozzle_model(getattr(client, "model", None)) else 1
            for fp, f in zip(filaments_payload, filaments, strict=True):
                fp["model_index"] = new_auto_model_index(
                    extruder_count=extruder_count, extruder_id=int(fp["extruder_id"] or 0), slot_position=f.slot_id
                )
                fp["color"] = _tray_colour(client.state, f.ams_id, f.slot_id)
            indexes = [fp["model_index"] for fp in filaments_payload]
            if len(set(indexes)) != len(indexes):
                raise ValueError("Two filaments would print on the same calibration object")

        sequence_id: str | None = None
        print_queue_item_id: int | None = None

        if method == CaliMethod.AUTO and cali_mode == CaliMode.AUTO_PA_LINE and pa_method == "auto":
            ok, sequence_id = client.extrusion_cali_start(
                nozzle_diameter=nozzle_diameter,
                cali_mode=0,
                filaments=filaments_payload,
            )
            if not ok:
                raise ValueError("MQTT publish failed")
        elif method == CaliMethod.AUTO and cali_mode == CaliMode.FLOW_RATE:
            for fp, f in zip(filaments_payload, filaments, strict=True):
                fp["flow_rate"] = f.flow_rate
            ok, sequence_id = client.flow_rate_cali_start(
                nozzle_diameter=nozzle_diameter,
                filaments=filaments_payload,
            )
            if not ok:
                raise ValueError("MQTT publish failed")
        else:
            # MANUAL path → _run_calibration_print (shared with Flow Rate's
            # pass-2 dispatch). Bundle the wizard args into a JSON-serialisable
            # dict and stash on the session row so a future stage-2 redispatch
            # can re-run with the same configuration.
            if not filaments:
                raise ValueError("manual calibration needs at least one filament")
            dispatch_args = {
                "spec": dict(spec or {}),
                "printer_preset": printer_preset.model_dump() if printer_preset else None,
                "process_preset": process_preset.model_dump() if process_preset else None,
                "filament_presets": [r.model_dump() for r in (filament_presets or [])],
                "slicer": slicer,
                "bed_type": bed_type,
                "print_options": print_options,
                "swap_macros": swap_macros,
            }
            session = await self._run_calibration_print(
                db=db,
                printer_id=printer_id,
                cali_mode=cali_mode,
                method=method,
                nozzle_diameter=nozzle_diameter,
                nozzle_volume_type=nozzle_volume_type,
                extruder_id=extruder_id,
                filaments_payload=filaments_payload,
                ams_id=filaments[0].ams_id,
                slot_id=filaments[0].slot_id,
                tray_id=filaments[0].tray_id,
                user_id=user_id,
                user=user,
                dispatch_args=dispatch_args,
                pass_n=1,
                sequence_id=sequence_id,
                stage=1,
            )

        # AUTO paths (AUTO_PA_LINE / FLOW_RATE) didn't enqueue a queue
        # item — they kicked MQTT extrusion_cali_* directly. Persist
        # their session row here. Manual path already created+linked
        # the session in the elif branch above.
        if "session" not in locals():
            session = CalibrationSession(
                printer_id=printer_id,
                user_id=user_id,
                cali_mode=cali_mode.value,
                method=method.value,
                nozzle_diameter=nozzle_diameter,
                nozzle_volume_type=nozzle_volume_type,
                extruder_id=extruder_id,
                filaments_json=json.dumps(filaments_payload),
                status="running",
                mqtt_sequence_id=sequence_id,
                stage=1,
                print_queue_item_id=None,
            )
            db.add(session)
            await db.commit()
            await db.refresh(session)
        await broadcast_calibration_event(
            printer_id=printer_id,
            event="started",
            payload={"session_id": session.id, "cali_mode": cali_mode.value, "method": method.value},
        )
        return session

    async def submit_manual_result(
        self,
        *,
        db: AsyncSession,
        session_id: int,
        best_line_index: int | None = None,
        pa_k_value: float | None = None,
        coarse_modifier: int | None = None,
        skip_fine: bool = False,
        fine_modifier: int | None = None,
        tower_result: float | None = None,
    ) -> ManualResultOut:
        s = (await db.execute(select(CalibrationSession).where(CalibrationSession.id == session_id))).scalar_one()
        cm = CaliMode(s.cali_mode)

        # PA / Flow saves happen at the "awaiting_user_input" step. Tower
        # sessions land at "saved" (on-complete handler), and the operator
        # records the measured result from the finish page afterwards — so
        # tower modes are also allowed through from "saved".
        _tower = is_tower_mode(cm)
        if s.status != "awaiting_user_input" and not (_tower and s.status == "saved"):
            raise ValueError(f"session not awaiting input (status={s.status})")

        if cm in (CaliMode.PA_LINE, CaliMode.PA_PATTERN, CaliMode.PA_TOWER):
            # Two save paths:
            # - ``pa_k_value``: operator reads the K label off the print
            #   (PA Line + PA Pattern) and types it directly — the
            #   cleanest path because it works for any custom start/
            #   end/step the operator picked.
            # - ``best_line_index``: PA Tower's measured-height-in-mm
            #   input, plugged into the Orca-wiki formula
            #   ``K = compute_pa_k(idx) = PA_LINE_RANGE.start +
            #   idx * PA_LINE_RANGE.step``. Compute_pa_k still uses BS's
            #   hardcoded 0.0/0.002 — fine for PA Tower since BS's PA
            #   Tower wizard ships that as its default range too.
            if pa_k_value is not None:
                k = pa_k_value
            elif best_line_index is not None:
                k = compute_pa_k(best_line_index)
            else:
                raise ValueError("pa_k_value or best_line_index required for PA mode")
            row = await self.save_result(
                db=db,
                session=s,
                payload=ResultPayload(
                    pa_k_value=k,
                    source="manual",
                    name=f"{s.cali_mode} K={k:.4f}",
                ),
            )
            return ManualResultOut(saved_rows=[row])

        if cm == CaliMode.FLOW_RATE and s.stage == 1:
            if coarse_modifier is None:
                raise ValueError("coarse_modifier required for Flow Rate stage 1")
            # Baseline = the operator's current filament_flow_ratio captured at
            # session start. BS centers pass-1 blocks on this same value, so
            # the saved coarse result must use it (not a hardcoded 1.0).
            baseline = _flow_rate_baseline_from_session(s)
            coarse = compute_flow_ratio_coarse(coarse_modifier, baseline=baseline)
            s.coarse_ratio = coarse
            await db.commit()
            if skip_fine:
                row = await self.save_result(
                    db=db,
                    session=s,
                    payload=ResultPayload(
                        flow_ratio=coarse,
                        source="manual",
                        name=f"flow_rate {coarse:.3f} (coarse only)",
                    ),
                )
                return ManualResultOut(saved_rows=[row])
            stage2 = await self._start_flow_rate_stage2(db=db, parent=s)
            return ManualResultOut(next_session_id=stage2.id)

        if cm == CaliMode.FLOW_RATE and s.stage == 2:
            if fine_modifier is None:
                raise ValueError("fine_modifier required for Flow Rate stage 2")
            if s.coarse_ratio is None:
                raise ValueError("stage-2 session missing coarse_ratio")
            fine = compute_flow_ratio_fine(s.coarse_ratio, fine_modifier)
            row = await self.save_result(
                db=db,
                session=s,
                payload=ResultPayload(
                    flow_ratio=fine,
                    source="manual",
                    name=f"flow_rate {fine:.3f}",
                ),
            )
            return ManualResultOut(saved_rows=[row])

        if _tower:
            if tower_result is None:
                raise ValueError(f"tower_result required for mode {cm}")
            row = await self.save_tower_result(db=db, session=s, tower_result=tower_result)
            return ManualResultOut(saved_rows=[row])

        raise ValueError(f"submit_manual_result unsupported for mode {cm}")

    async def save_tower_result(
        self,
        *,
        db: AsyncSession,
        session: CalibrationSession,
        tower_result: float,
    ) -> FilamentCalibration:
        """Persist a tower-test result as an inert ``filament_calibration`` row.

        Tower modes (VFA, Vol Speed; later Temp, Retraction) are
        print-and-eyeball: the value is a slicer-side setting with no
        printer runtime knob, so there is nothing to push or auto-bind.
        The row is kept purely as a farm record — written ``is_active=False``
        (so it never collides with the partial-unique active index, and
        never deactivates the combo's PA / Flow K-profile row), with no MQTT
        and no ``cali_idx`` binding. ``pa_k_value`` / ``flow_ratio`` stay
        NULL; ``tower_result`` carries the value, unit implied by ``cali_mode``.
        """
        fil = json.loads(session.filaments_json)[0]
        new_row = FilamentCalibration(
            printer_id=session.printer_id,
            filament_id=fil["filament_id"],
            filament_setting_id=fil.get("setting_id") or None,
            nozzle_diameter=session.nozzle_diameter,
            nozzle_volume_type=session.nozzle_volume_type,
            extruder_id=session.extruder_id,
            tower_result=tower_result,
            cali_mode=session.cali_mode,
            source="manual",
            is_active=False,
            name=f"{session.cali_mode} {tower_result:g}",
            nozzle_id=generate_nozzle_id(NozzleVolumeType(session.nozzle_volume_type), session.nozzle_diameter),
            calibrated_by_user_id=session.user_id,
        )
        db.add(new_row)
        await _set_session_status(db, session, "saved")
        await db.refresh(new_row)
        await broadcast_calibration_event(
            printer_id=session.printer_id,
            event="saved",
            payload={"session_id": session.id, "filament_calibration_id": new_row.id},
        )
        return new_row

    async def _start_flow_rate_stage2(
        self,
        *,
        db: AsyncSession,
        parent: CalibrationSession,
    ) -> CalibrationSession:
        """Slice + FTP + dispatch Flow Rate's fine pass for an existing
        coarse-saved session (Wave 5).

        Reads the parent session's stored wizard args (``dispatch_args_json``
        from start_calibration), reconstructs the filaments payload from
        ``filaments_json``, and re-runs :meth:`_run_calibration_print` with
        ``pass_n=2`` + ``baseline_flow_ratio=parent.coarse_ratio`` so the
        fine 10-block plate prints centred on the coarse pick. The helper
        creates the stage-2 ``CalibrationSession`` row itself with
        ``stage=2`` + ``parent_session_id`` + ``coarse_ratio`` linked.
        """
        if not parent.dispatch_args_json:
            raise ValueError(
                "Flow Rate stage 2 needs parent.dispatch_args_json from start_calibration; "
                "found NULL – parent session was created before m070, retry the calibration."
            )
        if parent.coarse_ratio is None or parent.coarse_ratio <= 0:
            raise ValueError(f"Flow Rate stage 2: parent has no valid coarse_ratio ({parent.coarse_ratio!r})")

        dispatch_args = json.loads(parent.dispatch_args_json)
        filaments_payload = json.loads(parent.filaments_json) if parent.filaments_json else []
        if not filaments_payload:
            raise ValueError("Flow Rate stage 2: parent has empty filaments_json")
        first = filaments_payload[0]

        return await self._run_calibration_print(
            db=db,
            printer_id=parent.printer_id,
            cali_mode=CaliMode(parent.cali_mode),
            method=CaliMethod(parent.method),
            nozzle_diameter=parent.nozzle_diameter,
            nozzle_volume_type=parent.nozzle_volume_type,
            extruder_id=parent.extruder_id,
            filaments_payload=filaments_payload,
            ams_id=int(first.get("ams_id", 0)),
            slot_id=int(first.get("slot_id", 0)),
            tray_id=int(first.get("tray_id", 0)),
            user_id=parent.user_id,
            user=None,  # cloud-resolve walks the operator's stored token via the dispatch_args' refs
            dispatch_args=dispatch_args,
            pass_n=2,
            baseline_flow_ratio=parent.coarse_ratio,
            stage=2,
            parent_session_id=parent.id,
            coarse_ratio=parent.coarse_ratio,
        )

    async def submit_auto_result(
        self,
        *,
        db: AsyncSession,
        session_id: int,
        edits: list[dict],
    ) -> list[FilamentCalibration]:
        s = (await db.execute(select(CalibrationSession).where(CalibrationSession.id == session_id))).scalar_one()
        if s.status != "awaiting_user_input":
            raise ValueError(f"session not awaiting input (status={s.status})")

        client = printer_manager.get_client(s.printer_id)
        if not client:
            raise ValueError("Printer not online")

        # X1 auto-flow delivers the flow ratio via the same push slot as PA's
        # k_value — the firmware reuses the field. Branch by session.cali_mode
        # so each row lands in the right column (pa_k_value vs flow_ratio).
        is_flow = CaliMode(s.cali_mode) == CaliMode.FLOW_RATE
        results_by_tray = {r.tray_id: r for r in client.state.extrusion_cali_results}
        # Each result is saved under ITS filament and tray: ``save_result`` used to read
        # the session's first filament for every row of a multi-filament run.
        session_filaments = json.loads(s.filaments_json or "[]")
        saved: list[FilamentCalibration] = []
        for edit in edits:
            if not edit.get("save", True):
                continue
            base = results_by_tray.get(edit["tray_id"])
            if base is None:
                continue
            filament = next((f for f in session_filaments if f.get("tray_id") == base.tray_id), None)
            # edit.get(...) returns the value even when it's None — fall back
            # to base.* explicitly so user-omitted fields don't blow up float().
            if is_flow:
                flow_raw = edit.get("flow_ratio")
                flow = float(flow_raw if flow_raw is not None else base.k_value)
                name = edit.get("name") or f"{base.filament_id} flow {flow:.3f}"
                row = await self.save_result(
                    db=db,
                    session=s,
                    payload=ResultPayload(
                        flow_ratio=flow,
                        confidence=base.confidence,
                        source="auto",
                        name=name,
                    ),
                    filament=filament,
                    apply=bool(edit.get("apply", True)),
                )
            else:
                k_raw = edit.get("k_value")
                k = float(k_raw if k_raw is not None else base.k_value)
                n_raw = edit.get("n_coef")
                n = float(n_raw if n_raw is not None else base.n_coef)
                name = edit.get("name") or f"{base.filament_id} PA {k:.4f}"
                row = await self.save_result(
                    db=db,
                    session=s,
                    payload=ResultPayload(
                        pa_k_value=k,
                        pa_n_coef=n,
                        confidence=base.confidence,
                        source="auto",
                        name=name,
                    ),
                    filament=filament,
                    apply=bool(edit.get("apply", True)),
                    result=base,
                )
            saved.append(row)
        return saved

    async def save_result(
        self,
        *,
        db: AsyncSession,
        session: CalibrationSession,
        payload: ResultPayload,
        filament: dict | None = None,
        apply: bool = True,
        result=None,
    ) -> FilamentCalibration:
        """Persist a calibration result row, push to printer history, auto-bind.

        ``apply=False`` (the review page's "Apply to slot" unticked) keeps steps 1 and 4
        out: the row is stored inactive and only written to the printer's K table —
        the slot keeps what it is bound to. Studio saves an automatic result to the
        table and selects nothing (``CalibUtils::set_PA_calib_result``).

        Side effects:
          1. UPDATE existing is_active rows for the combo → False (preserves history).
          2. INSERT new row with is_active=True.
          3. A pressure-advance result only: MQTT extrusion_cali_set → the printer's
             K table, in Studio's ``command_set_pa_calibration`` shape — the
             calibrated nozzle's ``nozzle_id`` and extruder, ``n_coef`` "0.0" for a
             manual result and the result's own value for an automatic one, a
             direct rack's hotend by ``nozzle_pos`` / ``nozzle_sn``.
          4. MQTT extrusion_cali_sel → bind to the slot (its slot within the unit —
             the global tray there selected another slot on AMS 2-4).
          5. session.status='saved'.

        A flow-rate result is kept here only: Studio stores it in the filament
        preset (``FlowRateWizard::on_cali_save`` → ``save_preset``) and sends the
        printer nothing — pushing it as a K value wrote a 0.98 into the K table
        and selected it on the slot.

        ``filament`` is the session filament the result is for (an automatic run
        names each row's tray); the first one when not given. ``result`` is the
        printer's automatic answer (``ExtrusionCaliResult``): Studio writes it back
        with the printer's own ``setting_id``, unit, slot, extruder and hotend
        (``CaliPASaveAutoPanel`` → ``command_set_pa_calibration``).
        """
        fil = filament or json.loads(session.filaments_json)[0]
        client = printer_manager.get_client(session.printer_id)
        rack_pos, rack_sn = _resolved_rack_hotend(client, fil)

        # Flip existing active rows to false (preserves history). Scope is
        # per-printer (m063) — calibrations don't share across instances.
        existing = (
            (
                await db.execute(
                    select(FilamentCalibration).where(
                        FilamentCalibration.printer_id == session.printer_id,
                        FilamentCalibration.filament_id == fil["filament_id"],
                        FilamentCalibration.nozzle_diameter == session.nozzle_diameter,
                        FilamentCalibration.nozzle_volume_type == session.nozzle_volume_type,
                        FilamentCalibration.extruder_id == session.extruder_id,
                        FilamentCalibration.is_active.is_(True),
                    )
                )
            )
            .scalars()
            .all()
        )
        if not apply:
            existing = []
        for row in existing:
            row.is_active = False
        # Commit the flip BEFORE the insert so the partial unique index sees
        # only one is_active row at a time.
        if existing:
            await db.commit()

        new_row = FilamentCalibration(
            printer_id=session.printer_id,
            filament_id=fil["filament_id"],
            filament_setting_id=fil.get("setting_id") or None,
            nozzle_diameter=session.nozzle_diameter,
            nozzle_volume_type=session.nozzle_volume_type,
            extruder_id=session.extruder_id,
            pa_k_value=payload.pa_k_value,
            pa_n_coef=payload.pa_n_coef,
            flow_ratio=payload.flow_ratio,
            confidence=payload.confidence,
            cali_mode=session.cali_mode,
            source=payload.source,
            is_active=apply,
            cali_idx=payload.cali_idx,
            name=payload.name or f"{fil['filament_id']} cali",
            nozzle_id=generate_nozzle_id(NozzleVolumeType(session.nozzle_volume_type), session.nozzle_diameter),
            nozzle_pos=rack_pos,
            nozzle_sn=rack_sn,
            calibrated_by_user_id=session.user_id,
        )
        db.add(new_row)
        await db.commit()
        await db.refresh(new_row)

        # MQTT push to the printer's K table + auto-bind — a pressure-advance result only.
        push_value = payload.pa_k_value
        slot_selected = False
        if client and client.state.connected and push_value is not None:
            wire = {
                "setting_id": _wire_setting_id(fil.get("setting_id")),
                "extruder_id": int(fil.get("extruder_id", session.extruder_id) or 0),
                "nozzle_pos": rack_pos,
                "nozzle_sn": rack_sn,
                "ams_id": 0,
                "slot_id": 0,
            }
            if result is not None:
                # The printer's own answer, as Studio forwards it (X2D: setting_id "",
                # nozzle_pos 1, nozzle_sn "N/A"); a direct rack keeps its resolved hotend.
                own_pos = getattr(result, "nozzle_pos_id", -1)
                wire.update(
                    setting_id=getattr(result, "setting_id", "") or "",
                    extruder_id=int(getattr(result, "extruder_id", wire["extruder_id"])),
                    ams_id=int(getattr(result, "ams_id", 0)),
                    slot_id=int(getattr(result, "slot_id", 0)),
                )
                if rack_pos is None and isinstance(own_pos, int) and own_pos >= 0:
                    wire.update(nozzle_pos=own_pos, nozzle_sn=getattr(result, "nozzle_sn", "") or "")
            client.extrusion_cali_set(
                tray_id=fil["tray_id"],
                k_value=push_value,
                nozzle_diameter=str(session.nozzle_diameter),
                nozzle_temp=fil.get("nozzle_temp", 220),
                filament_id=fil["filament_id"],
                name=payload.name,
                cali_idx=new_row.cali_idx if new_row.cali_idx is not None else -1,
                nozzle_id=new_row.nozzle_id,
                n_coef=(payload.pa_n_coef or 0.0) if payload.source == "auto" else "0.0",
                **wire,
            )

            # Q3 fix: MANUAL path doesn't ship cali_idx — printer auto-assigns
            # one when extrusion_cali_set arrives with cali_idx=-1. Round-trip
            # extrusion_cali_get to discover the assigned index, then bind.
            # AUTO path already has cali_idx in PACalibResult so this is a
            # no-op there.
            if new_row.cali_idx is None:
                try:
                    # A table that was not read raises (KProfileReadError) and
                    # lands in the except below: the calibration is saved, but
                    # its index is unknown, so it cannot be selected on the slot.
                    entries = await client.get_kprofiles(str(session.nozzle_diameter))
                    for kp in entries or []:
                        # On a direct rack the row of THIS hotend: the same name and K
                        # measured on another PrintTool is another row.
                        if rack_pos is not None and getattr(kp, "nozzle_pos", -1) not in (-1, rack_pos):
                            continue
                        if (
                            kp.filament_id == fil["filament_id"]
                            and kp.name == new_row.name
                            and abs(float(kp.k_value or 0) - float(push_value or 0)) < 1e-6
                        ):
                            new_row.cali_idx = int(kp.slot_id)
                            await db.commit()
                            break
                except Exception as e:
                    logger.warning("save_result: cali_idx round-trip failed: %s", e)

            if new_row.cali_idx is not None and apply:
                # The slot within its unit (``extrusion_cali_sel``'s ``tray_id``), not the global tray.
                slot_selected = (
                    client.extrusion_cali_sel(
                        ams_id=fil["ams_id"],
                        tray_id=fil.get("slot_id", fil["tray_id"]),
                        cali_idx=new_row.cali_idx,
                        filament_id=fil["filament_id"],
                        nozzle_diameter=str(session.nozzle_diameter),
                    )
                    is not False
                )
            elif apply:
                # Saved, but NOT selected on the slot: the slot stays on its old
                # K until the table is read and something binds it. Said, not
                # silent — "saved" alone read as "the slot prints with it".
                logger.warning(
                    "save_result: calibration %s saved on printer %s but not selected on AMS%s-T%s "
                    "(its index on the printer is unknown)",
                    new_row.id,
                    session.printer_id,
                    fil.get("ams_id"),
                    fil.get("tray_id"),
                )

        await _set_session_status(db, session, "saved")
        await broadcast_calibration_event(
            printer_id=session.printer_id,
            event="saved",
            payload={
                "session_id": session.id,
                "filament_calibration_id": new_row.id,
                "slot_selected": slot_selected,
            },
        )
        return new_row

    async def cancel_session(self, *, db: AsyncSession, session_id: int) -> None:
        """Cancel an in-flight session.

        - status=running auto: MQTT print.command='stop'.
        - status=running manual w/ print active: same.
        - status=awaiting_user_input: just mark cancelled.
        """
        s = (await db.execute(select(CalibrationSession).where(CalibrationSession.id == session_id))).scalar_one()
        if s.status in ("saved", "printed", "cancelled", "failed"):
            return

        client = printer_manager.get_client(s.printer_id)
        if s.status == "running" and client:
            stop_fn = getattr(client, "stop_print", None)
            if callable(stop_fn):
                stop_fn()
        await _set_session_status(db, s, "cancelled")
        await broadcast_calibration_event(printer_id=s.printer_id, event="cancelled", payload={"session_id": s.id})


def _rack_hotend_of(client, layout, ams_id: int, slot_id: int) -> dict:
    """``{nozzle_pos, nozzle_sn}`` of the hotend a direct rack's tray leads to; ``{}`` elsewhere."""
    if client is None or not layout.direct_rack:
        return {}
    from backend.app.utils.slot_nozzle import slot_nozzle

    fed = slot_nozzle(client.state, ams_id, slot_id)
    if fed.nozzle_pos is None:
        return {}
    return {"nozzle_pos": fed.nozzle_pos, "nozzle_sn": fed.serial}


def _resolved_rack_hotend(client, fil: dict) -> tuple[int | None, str | None]:
    """The session hotend's ``nozzle_pos`` now — re-resolved by its serial, as Studio does (``CW:26-45``).

    A hotend moved to another dock since the start is found by its serial; one
    no longer on the rack keeps the stored position. ``(None, None)`` when the
    session named no rack hotend.
    """
    pos = fil.get("nozzle_pos")
    sn = fil.get("nozzle_sn") or None
    if pos is None:
        return None, None
    if sn and client is not None:
        for hotend in client.rack_state().hotends:
            if hotend.serial == sn:
                return hotend.nozzle_pos, sn
    return int(pos), sn


async def _effective_values(svc, profile_json: str, category: str) -> dict:
    """A preset's effective values as the sidecar resolves them (a Standard pick is only an
    ``inherits`` stub here), falling back to the JSON itself."""
    try:
        own = json.loads(profile_json)
    except (ValueError, TypeError):
        own = {}
    own = own if isinstance(own, dict) else {}
    try:
        resolved = await svc.resolve_profile(profile_json, category)
    except Exception:  # noqa: BLE001 — the values only tune a speed; the slice still runs
        logger.warning("auto PA: could not resolve the %s preset's values; using the preset as sent", category)
        return own
    return {**(resolved.values or {}), **own} if resolved.values else own


def _finish_calibration_slice(content: bytes, *, cali_mode: CaliMode, spec: dict, nozzle_diameter: float) -> bytes:
    """The sliced calibration file as it is stored: repaired, its ramp written in, its picture set.

    Each step rewrites the whole 3MF: a worker thread's job, never the event loop's.
    """
    # The slicer writes the model_settings.config of the file it exports with
    # unescaped quotes (upstream #3898); the calibration file is stored repaired,
    # as every other file BamDude slices.
    from backend.app.utils.threemf_tools import repair_3mf_model_settings

    slice_bytes = repair_3mf_model_settings(content)
    if cali_mode == CaliMode.VOL_SPEED_TOWER:
        from backend.app.services.calib_speed_ramp_patcher import patch_vol_speed_ramp

        try:
            slice_bytes = patch_vol_speed_ramp(
                slice_bytes,
                start=float(spec["start"]),
                step=float(spec["step"]),
                nozzle_diameter=nozzle_diameter,
            )
        except (KeyError, ValueError) as exc:
            raise ValueError(f"Vol Speed ramp patch failed: {exc}") from exc
    elif cali_mode == CaliMode.VFA_TOWER:
        from backend.app.services.calib_speed_ramp_patcher import patch_vfa_ramp

        try:
            slice_bytes = patch_vfa_ramp(
                slice_bytes,
                start=float(spec["start"]),
                step=float(spec["step"]),
            )
        except (KeyError, ValueError) as exc:
            raise ValueError(f"VFA ramp patch failed: {exc}") from exc
    elif cali_mode == CaliMode.TEMP_TOWER:
        from backend.app.services.calib_speed_ramp_patcher import patch_temp_tower

        try:
            slice_bytes = patch_temp_tower(slice_bytes, start=float(spec["start"]))
        except (KeyError, ValueError) as exc:
            raise ValueError(f"Temp ramp patch failed: {exc}") from exc
    elif cali_mode == CaliMode.RETRACTION_TOWER:
        from backend.app.services.calib_speed_ramp_patcher import patch_retraction_tower

        try:
            slice_bytes = patch_retraction_tower(
                slice_bytes,
                start=float(spec["start"]),
                step=float(spec["step"]),
            )
        except (KeyError, ValueError) as exc:
            raise ValueError(f"Retraction ramp patch failed: {exc}") from exc

    from backend.app.services.calib_thumbnail import apply_calibration_thumbnail

    return apply_calibration_thumbnail(slice_bytes, cali_mode)


async def _bake_auto_pa_line(
    *,
    db: AsyncSession,
    svc,
    printer_id: int,
    printer_json: str,
    process_json: str,
    filament_jsons: list[str],
    filaments_payload: list[dict],
    nozzle_diameter: float,
    nozzle_volume_type: str,
    bed_type: str | None,
) -> tuple[bytes, str]:
    """Studio's newer automatic PA template (``calib_auto_pa_line``) and its process overrides."""
    from backend.app.models.printer import Printer as PrinterModel
    from backend.app.services import auto_pa_gate
    from backend.app.services.calib_auto_pa_line import (
        AutoPaFilament,
        apply_auto_pa_process_overrides,
        build_auto_pa_line_3mf,
        filament_max_volumetric_speed,
        object_outer_wall_speeds,
    )
    from backend.app.services.calib_pa_line import bed_bbox_for_model, parse_bed_bbox_from_printer_json
    from backend.app.utils.printer_models import is_dual_nozzle_model

    printer_row = await db.get(PrinterModel, printer_id)
    model = printer_row.model if printer_row else None
    extruder_count = 2 if is_dual_nozzle_model(model) else 1
    # Studio reads these from the full config it built out of the presets; a Standard
    # preset is a stub here, so its values come from the sidecar that will slice it.
    process = await _effective_values(svc, process_json, "process")
    # The sidecar names the printer category "machine". A stub without the map would
    # leave the identity map, putting the left extruder (physical 1) on the X2D's Bowden.
    printer = await _effective_values(svc, printer_json, "machine")
    physical_map = [int(v) for v in (printer.get("physical_extruder_map") or []) if str(v).strip().isdigit()] or (
        # Every Bambu two-nozzle machine profile (fdm_bbl_3dp_002_common) maps [1, 0].
        [1, 0] if extruder_count == 2 else [0]
    )
    overridden_json = apply_auto_pa_process_overrides(process_json, nozzle_diameter=nozzle_diameter)
    overridden = json.loads(overridden_json)
    line_width = float(overridden["line_width"])
    layer_height = float(overridden["layer_height"])
    # Each filament's max volumetric speed comes from its own preset, as Studio's
    # ``get_preset_info`` reads it (the wizard's numbers are defaults for a sliced mode).
    for fp, fj in zip(filaments_payload, filament_jsons, strict=False):
        filament = await _effective_values(svc, fj, "filament")
        extruder_id = int(fp.get("extruder_id") or 0)
        value = filament_max_volumetric_speed(
            filament if isinstance(filament, dict) else {},
            extruder_type=auto_pa_gate.extruder_type(model, extruder_count, extruder_id),
            volume_type=nozzle_volume_type,
        )
        if value:
            fp["max_volumetric_speed"] = value
    ordered = sorted(filaments_payload, key=lambda fp: fp["model_index"])
    # Studio's ``find_optimal_PA_speed`` reads filament 0's max volumetric speed for every object.
    first_speed = float(ordered[0].get("max_volumetric_speed") or 0) if ordered else 0.0
    filaments: list[AutoPaFilament] = []
    speeds: dict[int, list[str]] = {}
    for fp in ordered:
        extruder_id = int(fp.get("extruder_id") or 0)
        speeds[fp["model_index"]] = object_outer_wall_speeds(
            process,
            logic_extruder_id=auto_pa_gate.to_logical_extruder_id(extruder_count, extruder_id),
            extruder_type=auto_pa_gate.extruder_type(model, extruder_count, extruder_id),
            volume_type=nozzle_volume_type,
            max_volumetric_speed=first_speed,
            line_width=line_width,
            layer_height=layer_height,
        )
        filaments.append(
            AutoPaFilament(
                model_index=fp["model_index"],
                extruder_id=extruder_id,
                color=fp.get("color") or "#000000",
                filament_id=fp.get("filament_id") or "",
                max_volumetric_speed=float(fp.get("max_volumetric_speed") or 0),
            )
        )
    option_keys: set[str] = set()
    for fj in filament_jsons:
        option_keys.update(await _effective_values(svc, fj, "filament"))
    bed = parse_bed_bbox_from_printer_json(json.dumps(printer)) or bed_bbox_for_model(model) or (0.0, 0.0, 256.0, 256.0)
    # Builds a whole zip: in a thread.
    bake = await asyncio.to_thread(
        build_auto_pa_line_3mf,
        asset_path=ASSET_ROOT / "pressure_advance" / auto_pa_gate.new_auto_asset(extruder_count),
        filaments=filaments,
        outer_wall_speeds=speeds,
        extruder_count=extruder_count,
        physical_extruder_map=physical_map,
        nozzle_volume_type=nozzle_volume_type,
        bed_bbox=bed,
        bed_type=bed_type,
        filament_option_keys=option_keys,
    )
    return bake, overridden_json


def _wire_setting_id(value: str | None) -> str:
    """The ``setting_id`` a K write names its preset by — Studio's ``preset.setting_id``.

    The wizard files a calibration under the preset it was sliced with, and a Standard
    pick is named by its NAME ("Generic PETG @BBL X2D 0.4 nozzle"); the printer's table
    takes the preset's id ("GFSG99_15"), as Studio's manual save sends it
    (``CaliPASaveManualPanel::get_result``). An id stays; a name the catalogue knows
    becomes its id; anything else — a user preset never synced — is "", as Studio has
    no id for it either.
    """
    from backend.app.utils import filament_catalog as catalog

    given = (value or "").strip()
    if not given or catalog.preset_for_setting_id(given) is not None or given.startswith(("PF", "GFS")):
        return given
    preset = catalog.preset_by_name(given, "bambu") or catalog.preset_by_name(given, "orca")
    return preset.setting_id if preset is not None else ""


async def _set_session_status(db: AsyncSession, session: CalibrationSession, status: str) -> None:
    """The one writer of a session's state, committed here.

    A terminal state lets the run's archive row drop its 3MF once its filament is charged
    (``calibration_archive_prune``: each side commits its fact, then reads the other's).
    """
    from backend.app.services import calibration_archive_prune

    session_id = session.id  # read before the commit expires it
    session.status = status
    await db.commit()
    if status in calibration_archive_prune.TERMINAL_SESSION_STATES:
        try:
            await calibration_archive_prune.session_ended(session_id)
        except Exception:  # noqa: BLE001 — the 3MF stays; the session's state is what matters
            logger.warning("Calibration session %s: its 3MF was not pruned", session_id, exc_info=True)


def _tray_colour(state, ams_id: int, slot_id: int) -> str:
    """The tray's colour as ``#RRGGBB`` (Studio's ``get_tray_filament_colour``), ``#000000`` if unknown."""
    ams = (getattr(state, "raw_data", None) or {}).get("ams") or {}
    units = ams.get("ams") if isinstance(ams, dict) else None
    trays: list = []
    for unit in units or []:
        if isinstance(unit, dict) and str(unit.get("id")) == str(ams_id):
            trays = unit.get("tray") or []
    if not trays:
        external = (getattr(state, "raw_data", None) or {}).get("vt_tray")
        trays = [external] if isinstance(external, dict) else []
        slot_id = int(trays[0].get("id", slot_id)) if trays and str(trays[0].get("id")) == str(ams_id) else slot_id
    for tray in trays:
        if isinstance(tray, dict) and str(tray.get("id")) == str(slot_id):
            colour = str(tray.get("tray_color") or "")
            if len(colour) >= 6:
                return "#" + colour[:6].upper()
    return "#000000"


async def reconcile_session_status(db: AsyncSession, session: CalibrationSession) -> bool:
    """Lazy-flip running → awaiting_user_input | saved | failed | cancelled.

    Auto path: PrinterState.extrusion_cali_status reports "completed" once
    the printer pushes extrusion_cali_get_result → flip to
    awaiting_user_input.

    Manual path: cascade through three signals in order:
      1. ``PrintQueueItem.status`` — primary signal when scheduler /
         on_print_complete wired it correctly.
      2. ``PrintArchive.status`` (via queue_item.archive_id) — fallback
         when the queue item is stuck at ``printing`` / ``pending`` but
         the print itself has actually finished (the archive's status
         is updated by on_print_complete even when the queue-item
         status update races something else).
      3. Cancelled / aborted dispatch — covered through queue_item or
         archive's ``cancelled`` / ``aborted`` statuses → session goes
         to ``cancelled`` so the wizard doesn't prompt for a save the
         user can't make.

    Returns True if status changed. Best-effort; never raises.
    """
    if session.status != "running":
        return False
    try:
        client = printer_manager.get_client(session.printer_id)
        new_status: str | None = None
        # Studio's newer automatic PA is a print (it carries the print's dispatch
        # args); the classic automatic runs are not.
        printed = session.method != "auto" or bool(session.dispatch_args_json)
        if not printed:
            if client and getattr(client.state, "extrusion_cali_status", "idle") == "completed":
                new_status = "saved" if is_tower_mode(session.cali_mode) else "awaiting_user_input"
        else:
            from backend.app.models.archive import PrintArchive  # local import
            from backend.app.models.print_queue import PrintQueueItem  # local import

            # Try both signals in parallel — whichever is terminal first
            # decides the new session status. on_print_complete sets
            # ``queue_item.status='completed'`` BEFORE flipping the
            # archive (the archive update happens ~400 lines later in
            # the same hook); auto-cleanup then DELETES the queue item.
            # So during the on_print_complete window we have
            # queue_item.status='completed' + archive.status='printing';
            # after the hook finishes we have queue_item=gone +
            # archive.status='completed'. Both paths need to terminate
            # the session — pick whichever transitions first.
            # A direct rack (H3C, P3C) saves its result like any printer since N01
            # stage C; a session it already ended ``printed`` (stage B) stays so.

            def _classify(state: str | None) -> str | None:
                if state in {"cancelled", "aborted"}:
                    return "cancelled"
                if state == "failed":
                    return "failed"
                if state == "completed":
                    return "saved" if is_tower_mode(session.cali_mode) else "awaiting_user_input"
                return None

            archive = (
                await db.execute(
                    select(PrintArchive)
                    .where(PrintArchive.calibration_session_id == session.id)
                    .order_by(PrintArchive.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if archive is not None:
                new_status = _classify(archive.status)
            if new_status is None and session.print_queue_item_id is not None:
                item = await db.get(PrintQueueItem, session.print_queue_item_id)
                # ⚠️ The row by its id AND its own session link (G03 D4): SQLite hands a deleted
                # row's id to the next queue row, and an unrelated job sitting ``completed`` read
                # as this calibration having printed. The enqueue stamps ``calibration_session_id``
                # on the row, so a row that is no calibration, or names another session, is not
                # this one. A calibration row with no link at all predates that stamp and keeps
                # the old answer.
                if item is not None and not (item.is_calibration and item.calibration_session_id in (None, session.id)):
                    item = None
                if item is not None:
                    new_status = _classify(item.status)
                elif archive is None:
                    # No print of it and no row any more: the job was deleted before it ever
                    # printed (any queue delete door). Left ``running``, the wizard waited for
                    # ever and ``start`` refused every new calibration on the printer. A NULL id
                    # is the window between the enqueue and the session storing it -- "not yet",
                    # never "gone" -- and is not asked here.
                    new_status = "cancelled"

        if printed and session.method == "auto" and new_status == "awaiting_user_input":
            # The print finished; its measurement is asked for until it arrives, as
            # Studio's calibration page does (``emit_get_PA_calib_results`` on every
            # update after FINISH).
            if client is None or getattr(client.state, "extrusion_cali_status", "idle") != "completed":
                if client is not None:
                    from backend.app.services.calibration_constants import to_string_nozzle_diameter

                    client.state.extrusion_cali_kind = "pa"
                    client.state.extrusion_cali_nozzle = str(session.nozzle_diameter)
                    client.extrusion_cali_query_result(
                        nozzle_diameter=to_string_nozzle_diameter(float(session.nozzle_diameter))
                    )
                new_status = None
        if new_status and new_status != session.status:
            await _set_session_status(db, session, new_status)
            # commit() expires attributes by default; the caller (route)
            # immediately serializes via pydantic.model_validate, which
            # would trigger a lazy reload of e.g. updated_at and fail
            # with MissingGreenlet outside the SQLAlchemy greenlet ctx.
            # Refresh here so attribute access stays sync-safe.
            await db.refresh(session)
            event = (
                "saved"
                if new_status == "saved"
                else (
                    "failed" if new_status == "failed" else ("cancelled" if new_status == "cancelled" else "completed")
                )
            )
            await broadcast_calibration_event(
                printer_id=session.printer_id,
                event=event,
                payload={"session_id": session.id},
            )
            return True
    except Exception:
        logger.exception("reconcile_session_status failed for session %s", session.id)
        return False
    return False


async def resolve_active_calibration(
    *,
    db: AsyncSession,
    printer_id: int,
    filament_id: str,
    nozzle_dia: float,
    nozzle_vol_type: str,
    extruder_id: int,
) -> FilamentCalibration | None:
    """Pure SELECT for the dispatch hook. Returns active row for the combo,
    or None if no calibration exists.

    Scope is per-printer-instance (m063) — two X1Cs in a farm don't share
    calibration rows.
    """
    return (
        await db.execute(
            select(FilamentCalibration).where(
                FilamentCalibration.printer_id == printer_id,
                FilamentCalibration.filament_id == filament_id,
                FilamentCalibration.nozzle_diameter == nozzle_dia,
                FilamentCalibration.nozzle_volume_type == nozzle_vol_type,
                FilamentCalibration.extruder_id == extruder_id,
                FilamentCalibration.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()


_NOZZLE_PREFIX_TO_VOL_TYPE = {
    "HS": "standard",
    "HH": "high_flow",
    "HU": "tpu_high_flow",
    "HB": "e3d_high_flow",
    "HY": "hybrid",
    # A direct rack's TPU285 hotend (BS ``nvtTPU285``, letter T).
    "HT": "tpu285",
}


def parse_nozzle_vol_type(nozzle_id: str | None) -> str:
    """Bambu nozzle IDs encode the volume class in their first two chars
    (``HS00-0.4`` = standard, ``HH00-0.4`` = high_flow, …). Unknown → standard."""
    if not nozzle_id:
        return "standard"
    prefix = nozzle_id[:2] if len(nozzle_id) >= 2 else ""
    return _NOZZLE_PREFIX_TO_VOL_TYPE.get(prefix, "standard")


async def derive_effective_filament_id(*, spool=None, slot_tray_info_idx: str | None = None, db=None) -> str | None:
    """Family used for the K-combo lookup — a thin wrapper over the resolver
    (spec A §5.1): the spool's family link outranks RFID outranks the legacy
    string. ``db`` is required when a spool is given; without it only the
    slot fallback answers.
    """
    if spool is not None and db is not None:
        from backend.app.services.filament_identity import resolve_spool

        resolved = await resolve_spool(db, spool)
        if resolved.family:
            # The id the slot is published under (``build_slot_assignment``): a
            # family under an OrcaSlicer "OF…" id is known to the printer, and so
            # to its K table, by Bambu's. Every other id is itself.
            from backend.app.utils import filament_catalog

            fid = resolved.family.filament_id
            return filament_catalog.bambu_filament_id(fid) or fid
    return slot_tray_info_idx or None


def _hotend_unknown(printer_id: int, state, ams_id: int, slot_id: int) -> bool:
    """Whether a dual-nozzle printer leaves it open which hotend an AMS slot feeds.

    True only for an AMS slot on a dual-nozzle model whose extruder map does not
    name that AMS (it reports 0xE right after connect). A single-nozzle printer
    has one hotend, and the external holder names its side itself. Behind a
    Filament Track Switch 0xE is the steady state of every AMS, never resolved
    by a later frame: there the binders keep their old default instead of
    binding nothing for good.
    """
    from backend.app.utils.printer_models import is_dual_nozzle_model
    from backend.app.utils.slot_nozzle import slot_extruder

    if ams_id == 255:
        return False
    if getattr(getattr(state, "fila_switch", None), "installed", False) is True:
        return False
    model = printer_manager.get_model(printer_id)
    if not isinstance(model, str) or not is_dual_nozzle_model(model):
        return False
    return slot_extruder(state, ams_id, slot_id) is None


async def apply_active_calibration_to_slot(
    *,
    db: AsyncSession,
    printer_id: int,
    ams_id: int,
    slot_id: int,
    filament_id: str,
    nozzle_diameter: float,
    nozzle_volume_type: str = "standard",
    extruder_id: int = 0,
    spool_id: int | None = None,
    bound_cali_idx: int | None = None,
    bound_k: float | None = None,
) -> tuple[bool, FilamentCalibration | None]:
    """Resolve the right calibration for a slot and fire ``extrusion_cali_sel``.

    Resolution chain (each step falls through to the next when no match):
      1. Explicit ``spool_k_profile`` link when ``spool_id`` given.
      2. Active ``filament_calibration`` row by combo
         (``printer_id``, ``filament_id``, ``nozzle``, ``vol_type``, ``extruder``).

    With a cache row in hand:
      A. Pull stable identity (``name`` + ``pa_k_value`` + ``filament_id``).
      B. Re-match against ``client.state.kprofiles`` to find the LIVE
         ``cali_idx`` — the printer may have reordered since the cache row was
         written. Stored ``cali_idx`` is a hint only.
      C. Fire ``extrusion_cali_sel`` with the live ``cali_idx``.

    Returns ``(fired, cache_row)``. ``fired=True`` iff MQTT was published.
    Stale cache (live list lacks the profile) returns ``(False, cache_row)``
    so the caller can decide whether to fall back.

    ``bound_cali_idx`` — the index the slot reports RIGHT NOW, for the one
    caller that runs on every AMS change (``main.on_ams_change``). When it
    already is the resolved profile's live index nothing is published and the
    answer is ``(False, cache_row)``. Every other caller leaves it ``None`` and
    publishes as before: a bind at assign or before a print is sent whatever
    the slot holds. ``bound_k`` — the K the slot reports beside that index: an
    index is numbered per nozzle table, so the same number with another K is
    another table's profile and IS published. A slot that reports no K is
    judged by its index alone.
    """
    if not filament_id:
        return False, None

    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        return False, None

    if _hotend_unknown(printer_id, client.state, ams_id, slot_id):
        # Every binder hands this helper ``extruder_or_default`` — 0 when the
        # printer does not say which hotend the slot feeds. On a dual-nozzle
        # machine that is the RIGHT hotend's calibration on a slot that may
        # feed the left (upstream bff7f6810). Unknown binds nothing; the slot
        # is bound by the next binder that runs once the map names it.
        logger.info(
            "K bind skipped printer=%s ams=%s slot=%s: the printer does not say which hotend this slot feeds",
            printer_id,
            ams_id,
            slot_id,
        )
        return False, None

    cache_row: FilamentCalibration | None = None

    if spool_id is not None:
        from sqlalchemy.orm import selectinload

        from backend.app.models.spool_k_profile import SpoolKProfile

        link_rows = (
            (
                await db.execute(
                    select(SpoolKProfile)
                    .options(selectinload(SpoolKProfile.filament_calibration))
                    .where(
                        SpoolKProfile.spool_id == spool_id,
                        SpoolKProfile.printer_id == printer_id,
                        SpoolKProfile.extruder == extruder_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        # A spool holds one link per extruder / diameter / flow type (the
        # identity BambuStudio gives a PA profile), so a Standard and a High
        # Flow link can share a nozzle diameter: prefer the one of the flow
        # asked for. Falling back to any link of the diameter keeps a spool
        # linked for one flow type binding as it did before the flow was known.
        same_nozzle = [
            ln.filament_calibration
            for ln in link_rows
            if ln.filament_calibration and abs(ln.filament_calibration.nozzle_diameter - nozzle_diameter) < 0.05
        ]
        cache_row = next(
            (fc for fc in same_nozzle if (fc.nozzle_volume_type or "standard") == nozzle_volume_type),
            same_nozzle[0] if same_nozzle else None,
        )

    if cache_row is None:
        cache_row = await resolve_active_calibration(
            db=db,
            printer_id=printer_id,
            filament_id=filament_id,
            nozzle_dia=nozzle_diameter,
            nozzle_vol_type=nozzle_volume_type,
            extruder_id=extruder_id,
        )
    if cache_row is None:
        return False, None

    target_k = cache_row.pa_k_value if cache_row.pa_k_value is not None else cache_row.flow_ratio
    if target_k is None or not cache_row.name:
        return False, cache_row

    # The live list holds every nozzle's table at once and ``cali_idx`` is
    # numbered per nozzle (and per hotend on a dual), so the match is scoped to
    # the calibration's own nozzle and extruder — an identical name + K in the
    # other table would otherwise bind that table's index.
    live_match = None
    for kp in client.state.kprofiles or []:
        try:
            kp_k = float(kp.k_value)
            kp_nozzle = float(kp.nozzle_diameter)
            kp_extruder = int(kp.extruder_id or 0)
        except (TypeError, ValueError):
            continue
        if (
            kp.name == cache_row.name
            and abs(kp_k - float(target_k)) < 1e-6
            and kp.filament_id == cache_row.filament_id
            and abs(kp_nozzle - float(cache_row.nozzle_diameter)) < 0.005
            and kp_extruder == int(cache_row.extruder_id or 0)
        ):
            live_match = kp
            break
    if live_match is None:
        return False, cache_row
    if (
        bound_cali_idx is not None
        and bound_cali_idx >= 0
        and int(live_match.slot_id) == bound_cali_idx
        and (bound_k is None or abs(bound_k - float(target_k)) < 0.0005)
    ):
        return False, cache_row

    try:
        sent = client.extrusion_cali_sel(
            ams_id=ams_id,
            tray_id=slot_id,
            cali_idx=int(live_match.slot_id),
            filament_id=cache_row.filament_id,
            nozzle_diameter=str(nozzle_diameter),
        )
        # A select the client did not publish (not connected, a slot the printer does
        # not have) bound nothing: answering "fired" made ``main.on_ams_change`` log
        # "Re-applied K-profile (drift detected)" on every AMS change without end.
        if sent is False:
            return False, cache_row
        # Hand the live cali_idx to any pending assignment read-back so the
        # verification can flag "filament loaded but K-profile not applied"
        # (upstream #2582). No-op when nothing is pending for this slot.
        client.note_assignment_cali_idx(ams_id, slot_id, int(live_match.slot_id))
        return True, cache_row
    except Exception as e:
        logger.warning(
            "apply_active_calibration_to_slot failed printer=%s ams=%s slot=%s: %s",
            printer_id,
            ams_id,
            slot_id,
            e,
        )
        return False, cache_row


async def _first_admin_user_id(db: AsyncSession) -> int | None:
    """Return the id of the lowest-id admin.

    Matches the ``User.is_admin`` rule: either the legacy ``role='admin'``
    flag or membership in the ``Administrators`` group. Used as the
    placeholder ``calibrated_by_user_id`` on rows synced from the printer's
    own K-profile list — those entries weren't created by any specific
    BamDude session, so we stamp the canonical admin. Returns ``None`` if
    no such user exists, in which case the column stays NULL — non-fatal.
    """
    from sqlalchemy import or_

    from backend.app.models.group import Group
    from backend.app.models.user import User

    stmt = (
        select(User.id)
        .outerjoin(User.groups)
        .where(or_(User.role == "admin", Group.name == "Administrators"))
        .order_by(User.id.asc())
        .limit(1)
    )
    return (await db.execute(stmt)).scalar()


def _live_nozzle_diameter(kp) -> float:
    """A live profile's nozzle diameter as the cache stores it (0.4 when unreadable)."""
    try:
        return float(kp.nozzle_diameter or 0.4)
    except (TypeError, ValueError):
        return 0.4


def _nozzle_key(diameter: float | None) -> float | None:
    """Diameters compared at the precision they are sold in — a float column
    and a parsed string must not disagree over 0.4 vs 0.4000000001."""
    return round(float(diameter), 2) if diameter is not None else None


async def sync_printer_kprofiles_to_cache(
    *,
    db: AsyncSession,
    printer_id: int,
) -> int:
    """Mirror the printer's live K-profile list into our cache.

    Idempotent. For each entry in ``client.state.kprofiles``, find or create a
    ``filament_calibration`` row keyed by stable identity. Refreshes the
    cached ``cali_idx`` on existing rows (printer reorders happen).

    New rows ship as ``is_active=False`` so user-managed activation stays
    explicit (matches the m064 backfill choice). ``calibrated_by_user_id``
    is stamped with the first admin's id as a placeholder for "this row
    came from the printer, not from a wizard session".

    Returns the count of rows touched (created or refreshed).
    """
    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        return 0
    live = client.state.kprofiles or []
    if not live:
        return 0

    default_user_id = await _first_admin_user_id(db)

    # State.nozzles is decoded per BS — pull flow class so we can fill in
    # nozzle_id for printers that don't ship a per-profile value (P1S, A1 mini).
    state_nozzles = getattr(client.state, "nozzles", []) or []

    # Hard-prune bookkeeping: snapshot every cache row for this printer.
    # Each one the live-list walk below matches gets discarded from the
    # set; whatever remains was deleted on the printer and gets hard-deleted
    # from our cache after the loop. Printer is the source of truth.
    cached_diameters: dict[int, float | None] = dict(
        (
            await db.execute(
                select(FilamentCalibration.id, FilamentCalibration.nozzle_diameter).where(
                    FilamentCalibration.printer_id == printer_id
                )
            )
        )
        .tuples()
        .all()
    )
    stale_ids: set[int] = set(cached_diameters)
    read_diameters = {_nozzle_key(_live_nozzle_diameter(kp)) for kp in live}

    touched = 0
    for kp in live:
        try:
            kp_k = float(kp.k_value)
        except (TypeError, ValueError):
            continue
        kp_nozzle_dia = _live_nozzle_diameter(kp)
        extruder_id = int(getattr(kp, "extruder_id", 0) or 0)
        kp_nozzle_id = getattr(kp, "nozzle_id", None) or getattr(kp, "nozzle_type", None)
        if not kp_nozzle_id and 0 <= extruder_id < len(state_nozzles):
            flow = getattr(state_nozzles[extruder_id], "nozzle_flow", "") or "standard"
            try:
                kp_nozzle_id = generate_nozzle_id(NozzleVolumeType(flow), kp_nozzle_dia)
            except ValueError:
                kp_nozzle_id = None
        vol_type = parse_nozzle_vol_type(kp_nozzle_id)
        kp_filament_id = getattr(kp, "filament_id", "") or ""
        kp_name = getattr(kp, "name", "") or f"{kp_filament_id} K={kp_k:.4f}"
        kp_setting_id = getattr(kp, "setting_id", None)
        try:
            kp_slot_id = int(getattr(kp, "slot_id", -1))
        except (TypeError, ValueError):
            kp_slot_id = None
        raw_pos = getattr(kp, "nozzle_pos", -1)
        kp_nozzle_pos = raw_pos if isinstance(raw_pos, int) and raw_pos >= 0 else None
        kp_nozzle_sn = (getattr(kp, "nozzle_sn", "") or None) if kp_nozzle_pos is not None else None

        # Match by combo only: (printer, filament_id, nozzle_dia, vol_type,
        # extruder). ``name`` and ``pa_k_value`` are NOT part of the key —
        # when the printer re-tunes the K for the same combo (operator
        # re-runs the wizard, or edits the slot from the Profiles UI), the
        # SAME row updates in place, including ``name`` and ``pa_k_value``.
        # ``LIMIT 1`` + ``ORDER BY is_active DESC, id DESC`` is a
        # deterministic single-row pick — not deduplication; legacy
        # history-row data (multiple rows per combo from the
        # name+pa_k_value-keyed era) gets resolved separately.
        existing = (
            await db.execute(
                select(FilamentCalibration)
                .where(
                    FilamentCalibration.printer_id == printer_id,
                    FilamentCalibration.filament_id == kp_filament_id,
                    FilamentCalibration.nozzle_diameter == kp_nozzle_dia,
                    FilamentCalibration.nozzle_volume_type == vol_type,
                    FilamentCalibration.extruder_id == extruder_id,
                )
                .order_by(FilamentCalibration.is_active.desc(), FilamentCalibration.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        if existing is None:
            db.add(
                FilamentCalibration(
                    printer_id=printer_id,
                    filament_id=kp_filament_id,
                    filament_setting_id=kp_setting_id,
                    nozzle_diameter=kp_nozzle_dia,
                    nozzle_volume_type=vol_type,
                    extruder_id=extruder_id,
                    pa_k_value=kp_k,
                    cali_mode="pa_line",
                    source="printer_sync",
                    is_active=False,
                    cali_idx=kp_slot_id,
                    name=kp_name,
                    nozzle_id=kp_nozzle_id,
                    nozzle_pos=kp_nozzle_pos,
                    nozzle_sn=kp_nozzle_sn,
                    calibrated_by_user_id=default_user_id,
                )
            )
            touched += 1
        else:
            stale_ids.discard(existing.id)
            row_touched = False
            # A direct rack: which hotend measured the row the printer holds now (provenance).
            if (existing.nozzle_pos, existing.nozzle_sn) != (kp_nozzle_pos, kp_nozzle_sn):
                existing.nozzle_pos, existing.nozzle_sn = kp_nozzle_pos, kp_nozzle_sn
                row_touched = True
            # ``name`` and ``pa_k_value`` are no longer part of the match
            # key, so mirror them from the printer the same way as the
            # other live-derived fields. Operator edit in Profiles UI
            # (slot rename, K re-tune) lands here.
            if existing.name != kp_name:
                existing.name = kp_name
                row_touched = True
            if existing.pa_k_value != kp_k:
                existing.pa_k_value = kp_k
                row_touched = True
            if existing.cali_idx != kp_slot_id:
                existing.cali_idx = kp_slot_id
                row_touched = True
            # Backfill nozzle_id on existing cache rows that pre-date the
            # column (or were created before save_result started writing it).
            if not existing.nozzle_id and kp_nozzle_id:
                existing.nozzle_id = kp_nozzle_id
                row_touched = True
            # Mirror filament_setting_id from the printer — the printer is the
            # source of truth, so any drift (manual DB edit, stale cloud-preset
            # id captured before re-tag) reconciles back to the live value.
            if kp_setting_id and existing.filament_setting_id != kp_setting_id:
                existing.filament_setting_id = kp_setting_id
                row_touched = True
            if row_touched:
                touched += 1

    # Only a nozzle whose table we HOLD can prove a row is gone. The live list
    # is filed per diameter and holds just the tables this client has read —
    # the fitted nozzles, plus whatever someone else happened to ask for — so
    # a row of any other diameter is unknown, not deleted. Before the list was
    # bucketed, one 0.6 reply here pruned every 0.4 calibration with its spool
    # links and notes. A diameter that answered with an EMPTY table is not in
    # ``live`` either, which keeps the rule this prune was written with: an
    # empty read is ambiguous between "zero profiles" and "not received", and
    # not worth wiping the cache on.
    # A direct rack reads its table whole (``supports_full_pa_calib_table``): once
    # that answer is held, a row missing from it is gone whatever its diameter.
    if getattr(client.state, "kprofiles_complete", False) is not True:
        stale_ids = {row_id for row_id in stale_ids if _nozzle_key(cached_diameters[row_id]) in read_diameters}

    # Hard prune. Whatever's left in ``stale_ids`` is a cache row the
    # printer no longer carries — delete it and everything keyed to it.
    # SQLite runs with foreign_keys=OFF, so the ON DELETE CASCADE /
    # SET NULL declared on the dependent tables won't fire on their own —
    # delete / null them explicitly so the behaviour is identical on
    # SQLite and PostgreSQL. ``calibration_session`` is intentionally
    # left untouched: it stays as calibration history even when the
    # resulting K-profile is gone from the printer.
    if stale_ids:
        from backend.app.models.calibration_audit import CalibrationAudit
        from backend.app.models.kprofile_note import KProfileNote
        from backend.app.models.spool_k_profile import SpoolKProfile
        from backend.app.models.spoolman_k_profile import SpoolmanKProfile

        await db.execute(delete(KProfileNote).where(KProfileNote.filament_calibration_id.in_(stale_ids)))
        await db.execute(delete(SpoolKProfile).where(SpoolKProfile.filament_calibration_id.in_(stale_ids)))
        await db.execute(delete(SpoolmanKProfile).where(SpoolmanKProfile.filament_calibration_id.in_(stale_ids)))
        await db.execute(
            update(CalibrationAudit)
            .where(CalibrationAudit.filament_calibration_id.in_(stale_ids))
            .values(filament_calibration_id=None)
        )
        await db.execute(delete(FilamentCalibration).where(FilamentCalibration.id.in_(stale_ids)))
        touched += len(stale_ids)

    if touched:
        await db.commit()
    return touched
