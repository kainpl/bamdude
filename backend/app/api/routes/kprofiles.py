"""API routes for K-profile (pressure advance) management."""

import asyncio
import json as _json
import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._printer_identity import printer_identity_matches
from backend.app.core.auth import RequirePermission
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.calibration_audit import CalibrationAudit
from backend.app.models.filament_calibration import FilamentCalibration
from backend.app.models.kprofile_note import KProfileNote as KProfileNoteModel
from backend.app.models.printer import Printer
from backend.app.models.user import User
from backend.app.schemas.kprofile import (
    KProfile,
    KProfileCreate,
    KProfileDelete,
    KProfileNote,
    KProfileNoteResponse,
    KProfilesResponse,
)
from backend.app.services.printer_manager import printer_manager, tray_layout_of
from backend.app.utils.printer_configs import supports_nozzle_flow_type

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/printers/{printer_id}/kprofiles", tags=["kprofiles"], dependencies=[Depends(printer_identity_matches)]
)


async def _resolve_fc_id_for_audit(
    db: AsyncSession,
    *,
    printer_id: int,
    profile: KProfileCreate | KProfileDelete,
) -> int | None:
    """Best-effort link from an inbound K-profile payload to a `filament_calibration` row.

    Used purely for the audit FK; never raises. Tries cali_idx first (set
    on every existing-profile path), then falls back to the stable
    identity used elsewhere (filament_id + name + pa_k_value).
    """
    # ``cali_idx`` is numbered per nozzle and per hotend, and the cache keeps
    # every nozzle's rows — so both lookups are scoped to the profile's own.
    try:
        nozzle = float(profile.nozzle_diameter)
    except (TypeError, ValueError):
        return None
    same_nozzle = (
        FilamentCalibration.printer_id == printer_id,
        FilamentCalibration.nozzle_diameter.between(nozzle - 0.005, nozzle + 0.005),
        FilamentCalibration.extruder_id == (profile.extruder_id or 0),
    )
    cali_idx = getattr(profile, "slot_id", 0) or 0
    if cali_idx > 0:
        row_id = (
            await db.execute(
                select(FilamentCalibration.id).where(*same_nozzle, FilamentCalibration.cali_idx == cali_idx)
            )
        ).scalar()
        if row_id:
            return row_id
    name = getattr(profile, "name", None)
    filament_id = getattr(profile, "filament_id", None)
    k_value_raw = getattr(profile, "k_value", None)
    if not (name and filament_id and k_value_raw is not None):
        return None
    try:
        k_value = float(k_value_raw)
    except (TypeError, ValueError):
        return None
    return (
        await db.execute(
            select(FilamentCalibration.id).where(
                *same_nozzle,
                FilamentCalibration.filament_id == filament_id,
                FilamentCalibration.name == name,
                FilamentCalibration.pa_k_value == k_value,
            )
        )
    ).scalar()


async def _write_verdict(client, sequence_id) -> tuple[bool, str, bool]:
    """The printer's verdict on a K write, and whether to call it confirmed.

    A missing answer is reported ("sent, not confirmed") only where this
    connection has answered such a write before. Firmware that never answers
    them would otherwise have every save reported that way; there silence says
    nothing and the write is the quiet success it always was. A refusal is a
    failure everywhere.
    """
    ack_ok, ack_detail, confirmed = await client.await_cali_verdict(sequence_id)
    if ack_ok and not confirmed and sequence_id and not client.answers_cali_writes:
        confirmed = True
    return ack_ok, ack_detail, confirmed


def _audit_result(audit_error: str | None, confirmed: bool) -> str:
    """The audit's verdict on a K-profile write.

    ``unconfirmed`` = sent, and the printer never answered. Silence is not a
    refusal, so the request still succeeds — but it is not ``ok`` either: an
    unanswered write and a confirmed one used to be the same row
    (upstream f45cc599f).
    """
    if audit_error is not None:
        return "error"
    return "ok" if confirmed else "unconfirmed"


async def _audit_kprofile(
    db: AsyncSession,
    *,
    printer_id: int,
    user: User | None,
    action: str,
    payload: dict,
    filament_calibration_id: int | None,
    result: str = "ok",
    error: str | None = None,
) -> None:
    """Mirror filament_calibration.py::_audit but lighter — kprofile routes
    never carry a calibration session_id or MQTT sequence_id."""
    db.add(
        CalibrationAudit(
            printer_id=printer_id,
            user_id=user.id if user else None,
            session_id=None,
            filament_calibration_id=filament_calibration_id,
            action=action,
            payload_json=_json.dumps(payload, default=str),
            sequence_id=None,
            result=result,
            error_message=error,
        )
    )
    await db.commit()


@router.get("/", response_model=KProfilesResponse)
async def get_kprofiles(
    printer_id: int,
    nozzle_diameter: str = "0.4",
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.KPROFILES_READ),
):
    """Get K-profiles from a printer.

    Args:
        printer_id: ID of the printer
        nozzle_diameter: Filter by nozzle diameter (default: "0.4")
    """
    # Check printer exists
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    # Get MQTT client for printer
    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")

    # Request K-profiles from printer. No answer is NOT an empty table (upstream
    # 080d866fb): answering 200 with nothing made the page offer "create the
    # first profile" over profiles that exist, and left the Configure Slot
    # dialog nothing to pre-select — its save then cleared the slot's K.
    from backend.app.services.bambu_mqtt import KProfileReadError

    try:
        profiles = await client.get_kprofiles(nozzle_diameter=nozzle_diameter)
    except KProfileReadError as exc:
        raise HTTPException(
            504,
            detail={
                "error": "kprofiles_unread",
                "message": "The printer did not answer the K-profile request",
            },
        ) from exc

    # Mirror live profiles into our cache so every visible cali_idx maps to a
    # stable filament_calibration.id (Wave 7b sync wire-in). Idempotent.
    from backend.app.models.filament_calibration import FilamentCalibration
    from backend.app.services.calibration_service import sync_printer_kprofiles_to_cache

    try:
        await sync_printer_kprofiles_to_cache(db=db, printer_id=printer_id)
    except Exception as e:  # pragma: no cover — best-effort
        logger.warning("kprofile listing: sync_printer_kprofiles_to_cache failed: %s", e)

    fc_id_by_cali_idx: dict[int, int] = {}
    if profiles:
        rows = (
            (
                await db.execute(
                    select(FilamentCalibration).where(
                        FilamentCalibration.printer_id == printer_id,
                        FilamentCalibration.cali_idx.is_not(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        # Match by stable identity (name + filament_id + pa_k_value) so a
        # printer-side reorder of cali_idx doesn't break the lookup — within the
        # profile's own nozzle and extruder: the cache keeps every nozzle's rows,
        # and the same name + K calibrated on 0.4 and 0.6 is two profiles.
        for p in profiles:
            try:
                p_k = float(p.k_value)
                p_nozzle = float(p.nozzle_diameter)
                p_extruder = int(p.extruder_id or 0)
            except (TypeError, ValueError):
                continue
            for fc in rows:
                if (
                    fc.name == p.name
                    and fc.filament_id == p.filament_id
                    and fc.pa_k_value is not None
                    and abs(fc.pa_k_value - p_k) < 1e-6
                    and abs(fc.nozzle_diameter - p_nozzle) < 0.005
                    and (fc.extruder_id or 0) == p_extruder
                ):
                    fc_id_by_cali_idx[int(p.slot_id)] = fc.id
                    break

    return KProfilesResponse(
        profiles=[
            KProfile(
                slot_id=p.slot_id,
                extruder_id=p.extruder_id,
                nozzle_id=p.nozzle_id,
                nozzle_diameter=p.nozzle_diameter,
                filament_id=p.filament_id,
                name=p.name,
                k_value=p.k_value,
                n_coef=p.n_coef,
                ams_id=p.ams_id,
                tray_id=p.tray_id,
                setting_id=p.setting_id,
                nozzle_pos=getattr(p, "nozzle_pos", -1),
                nozzle_sn=getattr(p, "nozzle_sn", "") or "",
            )
            for p in profiles
        ],
        nozzle_diameter=nozzle_diameter,
        fc_id_by_cali_idx=fc_id_by_cali_idx,
        supports_flow_type=supports_nozzle_flow_type(
            printer.model,
            live_flow_type_supported=client.state.enable_np or client.state.has_extra_flow_type,
        ),
        print_tool_count=_print_tool_count(printer_id),
    )


def _print_tool_count(printer_id: int) -> int:
    """A direct rack's PrintTools (Studio's history tabs), 0 for every other printer."""
    layout = tray_layout_of(printer_id, printer_manager)
    return layout.rack_size if layout.direct_rack else 0


@router.post("/", response_model=dict)
async def set_kprofile(
    printer_id: int,
    profile: KProfileCreate,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.KPROFILES_UPDATE),
):
    """Create or update a K-profile on the printer.

    For H2D edits (slot_id > 0), this performs an in-place edit using cali_idx.
    For other printers or new profiles, this adds a new profile.

    Args:
        printer_id: ID of the printer
        profile: K-profile data to set
    """
    is_edit = profile.slot_id > 0
    operation = "edit" if is_edit else "add"

    logger.info(
        f"[API] set_kprofile ({operation}): printer={printer_id}, slot_id={profile.slot_id}, "
        f"extruder_id={profile.extruder_id}, nozzle_id={profile.nozzle_id}, "
        f"name={profile.name}, filament_id={profile.filament_id}, k_value={profile.k_value}"
    )

    # Check printer exists
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    # Get MQTT client for printer
    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")

    if is_edit:
        # BS-parity in-place edit. CaliHistoryDialog.cpp:474-493 ("Edit"
        # button) builds a PACalibResult with the row's existing cali_idx +
        # setting_id and ships it through CalibUtils::set_PA_calib_result —
        # no delete, no model-specific branching. DeviceManager.cpp:1864
        # (command_set_pa_calibration) sends a single extrusion_cali_set
        # with cali_idx + setting_id preserved, and DevCalib.cpp:151
        # (ExtrusionCalibSetParse) treats it as an in-place tray update on
        # every printer model. Earlier BamDude code did delete + 0.5s sleep
        # + add on non-H2D — empirical guess from the pre-fork era that
        # never matched what BS actually does. Drop it.
        logger.info("[API] In-place edit: cali_idx=%s", profile.slot_id)
        success = client.set_kprofile(
            filament_id=profile.filament_id,
            name=profile.name,
            k_value=profile.k_value,
            nozzle_diameter=profile.nozzle_diameter,
            nozzle_id=profile.nozzle_id,
            extruder_id=profile.extruder_id,
            setting_id=profile.setting_id,  # preserve — BS does the same
            slot_id=profile.slot_id,
            cali_idx=profile.slot_id,
            nozzle_pos=profile.nozzle_pos,
            nozzle_sn=profile.nozzle_sn,
            # The row's own N — BS edits the history entry it read, N included.
            n_coef=profile.n_coef,
        )
    else:
        # New profile: no cali_idx, so the firmware assigns a fresh row; the
        # setting_id is the filament's preset for this printer, as BS's
        # NewCalibrationHistoryDialog sends it.
        success = client.set_kprofile(
            filament_id=profile.filament_id,
            name=profile.name,
            k_value=profile.k_value,
            nozzle_diameter=profile.nozzle_diameter,
            nozzle_id=profile.nozzle_id,
            extruder_id=profile.extruder_id,
            setting_id=await _new_profile_setting_id(db, printer_id, client, profile, user),
            slot_id=0,
            nozzle_pos=profile.nozzle_pos,
            nozzle_sn=profile.nozzle_sn,
        )

    # The printer answers extrusion_cali_set with result/reason, echoing our
    # sequence_id. That answer used to be logged at DEBUG and dropped, so a write
    # the printer refused was reported to the user as saved. Awaited BEFORE the
    # audit row is written, so the audit records the printer's verdict rather
    # than the fact that bytes left the process.
    ack_ok, ack_detail, confirmed = await _write_verdict(client, success)

    fc_id = await _resolve_fc_id_for_audit(db, printer_id=printer_id, profile=profile)
    if not success:
        audit_error = "set_kprofile MQTT publish failed"
    elif not ack_ok:
        audit_error = f"printer rejected: {ack_detail}"
    else:
        audit_error = None
    await _audit_kprofile(
        db,
        printer_id=printer_id,
        user=user,
        action="kprofile_edit" if is_edit else "kprofile_add",
        payload=profile.model_dump(),
        filament_calibration_id=fc_id,
        result=_audit_result(audit_error, confirmed),
        error=audit_error,
    )

    if not success:
        raise HTTPException(500, "Failed to send K-profile command")
    if not ack_ok:
        raise HTTPException(500, f"Printer rejected the K-profile: {ack_detail}")

    message = "K-profile updated successfully" if is_edit else "K-profile added successfully"
    return {"success": True, "message": message, "confirmed": confirmed}


async def _new_profile_setting_id(
    db: AsyncSession, printer_id: int, client, profile: KProfileCreate, user: User | None
) -> str | None:
    """The filament's preset for this printer and nozzle, as BS's new-profile dialog names it —
    of the user presets, only those the requesting person may use."""
    from backend.app.services.slot_assignment import printer_setting_id

    return await printer_setting_id(
        db,
        filament_id=profile.filament_id,
        printer_model=printer_manager.get_model(printer_id),
        nozzle_diameter=profile.nozzle_diameter,
        supports_user_preset=bool(getattr(client.state, "support_user_preset", False)),
        preset_owner=user,
    )


@router.post("/batch", response_model=dict)
async def set_kprofiles_batch(
    printer_id: int,
    profiles: list[KProfileCreate],
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.KPROFILES_UPDATE),
):
    """Create multiple K-profiles in a single command (for dual-nozzle).

    This sends all profiles in one MQTT command, which is more reliable
    for dual-nozzle printers that may not handle sequential commands well.

    Args:
        printer_id: ID of the printer
        profiles: List of K-profiles to set
    """
    if not profiles:
        raise HTTPException(400, "No profiles provided")

    logger.info("[API] set_kprofiles_batch: printer=%s, %s profiles", printer_id, len(profiles))
    for p in profiles:
        logger.info("  - extruder_id=%s, name=%s, k_value=%s", p.extruder_id, p.name, p.k_value)

    # Check printer exists
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    # Get MQTT client for printer
    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")

    # Build list of profile dicts for batch command
    profile_dicts = [
        {
            "filament_id": p.filament_id,
            "name": p.name,
            "k_value": p.k_value,
            "n_coef": p.n_coef,
            "nozzle_id": p.nozzle_id,
            "extruder_id": p.extruder_id,
            "setting_id": p.setting_id
            or (await _new_profile_setting_id(db, printer_id, client, p, user) if p.slot_id == 0 else None),
            "slot_id": p.slot_id,
            "nozzle_pos": p.nozzle_pos,
            "nozzle_sn": p.nozzle_sn,
        }
        for p in profiles
    ]

    # Get nozzle_diameter from first profile (all should have same)
    nozzle_diameter = profiles[0].nozzle_diameter

    success = client.set_kprofiles_batch(profile_dicts, nozzle_diameter)
    ack_ok, ack_detail, confirmed = await _write_verdict(client, success)

    if not success:
        audit_error = "set_kprofiles_batch MQTT publish failed"
    elif not ack_ok:
        audit_error = f"printer rejected: {ack_detail}"
    else:
        audit_error = None
    await _audit_kprofile(
        db,
        printer_id=printer_id,
        user=user,
        action="kprofile_batch_add",
        payload={"profiles": [p.model_dump() for p in profiles]},
        filament_calibration_id=None,
        result=_audit_result(audit_error, confirmed),
        error=audit_error,
    )

    if not success:
        raise HTTPException(500, "Failed to send K-profiles batch command")
    if not ack_ok:
        raise HTTPException(500, f"Printer rejected the K-profiles: {ack_detail}")

    return {"success": True, "message": f"Added {len(profiles)} K-profiles", "confirmed": confirmed}


@router.delete("/", response_model=dict)
async def delete_kprofile(
    printer_id: int,
    profile: KProfileDelete,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.KPROFILES_DELETE),
):
    """Delete a K-profile from the printer.

    Args:
        printer_id: ID of the printer
        profile: K-profile identification data for deletion
    """
    # Check printer exists
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    # Get MQTT client for printer
    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")

    # Send the delete command to printer
    logger.info(
        f"[API] delete_kprofile: printer={printer_id}, slot_id={profile.slot_id}, "
        f"setting_id={profile.setting_id}, filament_id={profile.filament_id}"
    )
    success = client.delete_kprofile(
        cali_idx=profile.slot_id,
        filament_id=profile.filament_id,
        nozzle_id=profile.nozzle_id,
        nozzle_diameter=profile.nozzle_diameter,
        extruder_id=profile.extruder_id,
        nozzle_pos=profile.nozzle_pos,
        nozzle_sn=profile.nozzle_sn,
    )

    ack_ok, ack_detail, confirmed = await _write_verdict(client, success)

    fc_id = await _resolve_fc_id_for_audit(db, printer_id=printer_id, profile=profile)
    if not success:
        audit_error = "delete_kprofile MQTT publish failed"
    elif not ack_ok:
        audit_error = f"printer rejected: {ack_detail}"
    else:
        audit_error = None
    await _audit_kprofile(
        db,
        printer_id=printer_id,
        user=user,
        action="kprofile_delete",
        payload=profile.model_dump(),
        filament_calibration_id=fc_id,
        result=_audit_result(audit_error, confirmed),
        error=audit_error,
    )

    if not success:
        raise HTTPException(500, "Failed to send K-profile delete command")
    if not ack_ok:
        raise HTTPException(500, f"Printer rejected the delete: {ack_detail}")

    # Wait for printer to process the delete before frontend refetches
    await asyncio.sleep(0.5)

    return {"success": True, "message": "K-profile deleted successfully", "confirmed": confirmed}


@router.get("/notes", response_model=KProfileNoteResponse)
async def get_kprofile_notes(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.KPROFILES_READ),
):
    """Return all K-profile notes for a printer, keyed by stable
    ``filament_calibration.id``.

    Re-keyed in m065 — old ``setting_id`` mapping is gone (it was unstable
    across restarts). Frontend joins this map with its
    ``cali_idx → fc_id`` lookup from the K-profile endpoint.
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    from backend.app.models.filament_calibration import FilamentCalibration

    result = await db.execute(
        select(KProfileNoteModel)
        .join(FilamentCalibration, KProfileNoteModel.filament_calibration_id == FilamentCalibration.id)
        .where(FilamentCalibration.printer_id == printer_id)
    )
    notes = result.scalars().all()
    return KProfileNoteResponse(notes={n.filament_calibration_id: n.note for n in notes})


async def _resolve_filament_calibration_id(
    db: AsyncSession,
    printer_id: int,
    *,
    explicit_fc_id: int | None,
    setting_id_hint: str | None,
) -> int | None:
    """Resolve a note request to a ``filament_calibration.id`` for the printer.

    Order: explicit fc_id wins. Otherwise look up the printer's live K-profile
    with matching ``setting_id`` → match by stable identity (name + k_value +
    filament_id) to an existing cache row. Returns ``None`` if neither path
    resolves (caller emits 404).
    """
    from backend.app.models.filament_calibration import FilamentCalibration

    if explicit_fc_id is not None:
        fc = (
            await db.execute(
                select(FilamentCalibration).where(
                    FilamentCalibration.id == explicit_fc_id,
                    FilamentCalibration.printer_id == printer_id,
                )
            )
        ).scalar_one_or_none()
        return fc.id if fc else None

    if not setting_id_hint:
        return None

    from backend.app.services.printer_manager import printer_manager

    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        return None

    # The live list holds every nozzle's table, and a preset's setting_id is the
    # same in each of them — so the hint names one profile only when exactly one
    # nozzle/hotend carries it. Otherwise it is ambiguous and nothing is chosen.
    candidates = [kp for kp in client.state.kprofiles or [] if (kp.setting_id or "") == setting_id_hint]
    if len({(kp.nozzle_diameter, kp.extruder_id) for kp in candidates}) != 1:
        return None
    target = candidates[0]
    try:
        target_k = float(target.k_value)
        target_nozzle = float(target.nozzle_diameter)
    except (TypeError, ValueError):
        return None

    # Scoped to the profile's own nozzle and hotend, and deterministic: the same
    # name + K on two nozzles is two rows, and a bare scalar_one_or_none raised
    # on them (a 500) instead of answering.
    fc_id = (
        await db.execute(
            select(FilamentCalibration.id)
            .where(
                FilamentCalibration.printer_id == printer_id,
                FilamentCalibration.filament_id == target.filament_id,
                FilamentCalibration.name == target.name,
                FilamentCalibration.pa_k_value == target_k,
                FilamentCalibration.nozzle_diameter.between(target_nozzle - 0.005, target_nozzle + 0.005),
                FilamentCalibration.extruder_id == int(target.extruder_id or 0),
            )
            .order_by(FilamentCalibration.is_active.desc(), FilamentCalibration.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return fc_id


@router.put("/notes", response_model=dict)
async def set_kprofile_note(
    printer_id: int,
    note_data: KProfileNote,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.KPROFILES_UPDATE),
):
    """Save or delete a note attached to a calibration entry."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    fc_id = await _resolve_filament_calibration_id(
        db,
        printer_id,
        explicit_fc_id=note_data.filament_calibration_id,
        setting_id_hint=note_data.setting_id,
    )
    if fc_id is None:
        raise HTTPException(404, "Calibration not found for this printer")

    existing = (
        await db.execute(select(KProfileNoteModel).where(KProfileNoteModel.filament_calibration_id == fc_id))
    ).scalar_one_or_none()

    if note_data.note.strip():
        if existing:
            existing.note = note_data.note
        else:
            db.add(KProfileNoteModel(filament_calibration_id=fc_id, note=note_data.note))
        await db.commit()
        return {"success": True, "message": "Note saved"}

    if existing:
        await db.delete(existing)
        await db.commit()
    return {"success": True, "message": "Note deleted"}


@router.delete("/notes/{filament_calibration_id}", response_model=dict)
async def delete_kprofile_note(
    printer_id: int,
    filament_calibration_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.KPROFILES_DELETE),
):
    """Delete the note for a specific calibration entry (keyed by stable PK)."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    fc_id = await _resolve_filament_calibration_id(
        db,
        printer_id,
        explicit_fc_id=filament_calibration_id,
        setting_id_hint=None,
    )
    if fc_id is None:
        raise HTTPException(404, "Calibration not found for this printer")

    existing = (
        await db.execute(select(KProfileNoteModel).where(KProfileNoteModel.filament_calibration_id == fc_id))
    ).scalar_one_or_none()
    if existing:
        await db.delete(existing)
        await db.commit()
    return {"success": True, "message": "Note deleted"}
