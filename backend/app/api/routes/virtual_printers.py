import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import (
    RequireAdmin,
    RequirePermission,
    get_current_active_user,
    get_current_user,
    require_permission,
    security,
    selected_api_key,
)
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.i18n.api_errors import json_error
from backend.app.models.user import User
from backend.app.schemas.virtual_printer import VPDiagnosticResult, VPNozzleDiameter, VPNozzleFlow

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/virtual-printers", tags=["virtual-printers"])

_STATUS_KEY = require_permission(Permission.SETTINGS_READ)


async def _person_or_status_key(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> User | None:
    """Every person signed in, or a key that may read settings as before (N37).

    Only for the public CA certificate: the Connect slicer page offers it to every person, and a
    key keeps the rule it had (``settings:read``).
    """
    if selected_api_key(request, credentials, x_api_key) is not None:
        return await _STATUS_KEY(request, credentials, x_api_key)
    return await get_current_user(credentials, request)


class VirtualPrinterCreate(BaseModel):
    name: str = "BamDude"
    enabled: bool = False
    mode: str = "file_manager"
    model: str | None = None
    nozzle_diameter: VPNozzleDiameter = "0.4"
    nozzle_flow: VPNozzleFlow = "standard"
    access_code: str | None = None
    target_printer_id: int | None = None
    # Per-VP destination folder in the library for incoming files (Audit-2).
    # NULL = library root. Validated to exist if non-NULL.
    target_folder_id: int | None = None
    auto_dispatch: bool = True
    queue_force_color_match: bool = False
    gcode_injection: bool = False
    save_ams_mapping: bool = False
    # Queue modes: Print queues, Send stays in the library (#153). On for a VP made now.
    send_to_library: bool = True
    bind_ip: str | None = None
    remote_interface_ip: str | None = None
    tailscale_disabled: bool = True


class VirtualPrinterUpdate(BaseModel):
    name: str | None = None
    enabled: bool | None = None
    mode: str | None = None
    model: str | None = None
    nozzle_diameter: VPNozzleDiameter | None = None
    nozzle_flow: VPNozzleFlow | None = None
    access_code: str | None = None
    target_printer_id: int | None = None
    # Pydantic can't distinguish "field not provided" from "field=null", so we
    # use this sentinel to explicitly clear target_printer_id (e.g. when the
    # operator switches a VP into auto-select mode).
    clear_target_printer: bool = False
    target_folder_id: int | None = None
    # Same sentinel pattern as ``clear_target_printer`` — lets the UI move
    # a VP back to "library root" without ambiguity.
    clear_target_folder: bool = False
    auto_dispatch: bool | None = None
    queue_force_color_match: bool | None = None
    gcode_injection: bool | None = None
    save_ams_mapping: bool | None = None
    send_to_library: bool | None = None
    bind_ip: str | None = None
    remote_interface_ip: str | None = None
    tailscale_disabled: bool | None = None

    @field_validator("nozzle_diameter", "nozzle_flow")
    @classmethod
    def nozzle_cannot_be_null(cls, value):
        # Omission preserves the saved pair; explicit null is not a setting.
        if value is None:
            raise ValueError("Nozzle configuration cannot be null")
        return value


def _resolve_printer_model(printer_model: str | None, serial: str | None = None) -> str | None:
    """Map a printer's model (display name or SSDP code) to a valid VP SSDP model code.

    Printers store display names like 'X1C' while VPs need SSDP codes like
    'BL-P001'. ``serial`` tells apart the codes one name covers (H2C: O1C or
    O1C2); see ``manager.model_code_for_printer``.
    """
    from backend.app.services.virtual_printer.manager import model_code_for_printer

    return model_code_for_printer(printer_model, serial)


async def _vp_to_dict(vp, db: AsyncSession, status: dict | None = None) -> dict:
    """Convert VirtualPrinter model to response dict.

    In proxy mode the surfaced serial is the target printer's actual serial
    (what the bridge advertises over SSDP / what slicers see — see the manager's
    ``is_proxy`` cert-subject path), not the self-generated suffix. Archive /
    queue / file-manager modes keep the self-generated serial since those modes
    never speak the target's identity. An orphaned target falls back to the
    self-generated serial so the card still renders (#—, VP proxy identity).
    """
    from backend.app.models.printer import Printer
    from backend.app.services.virtual_printer import VIRTUAL_PRINTER_MODELS
    from backend.app.services.virtual_printer.manager import DEFAULT_VIRTUAL_PRINTER_MODEL, _get_serial_for_model

    model_code = vp.model or DEFAULT_VIRTUAL_PRINTER_MODEL
    serial = _get_serial_for_model(model_code, vp.serial_suffix)
    if vp.mode == "proxy" and vp.target_printer_id:
        result = await db.execute(select(Printer.serial_number).where(Printer.id == vp.target_printer_id))
        target_serial = result.scalar_one_or_none()
        if target_serial:
            serial = target_serial

    return {
        "id": vp.id,
        "name": vp.name,
        "enabled": vp.enabled,
        "mode": vp.mode,
        "model": model_code,
        "model_name": VIRTUAL_PRINTER_MODELS.get(model_code, model_code),
        "nozzle_diameter": vp.nozzle_diameter,
        "nozzle_flow": vp.nozzle_flow,
        "access_code_set": bool(vp.access_code),
        "serial": serial,
        "target_printer_id": vp.target_printer_id,
        "target_folder_id": vp.target_folder_id,
        "auto_dispatch": vp.auto_dispatch,
        "queue_force_color_match": vp.queue_force_color_match,
        "gcode_injection": vp.gcode_injection,
        "save_ams_mapping": vp.save_ams_mapping,
        "send_to_library": vp.send_to_library,
        "bind_ip": vp.bind_ip,
        "remote_interface_ip": vp.remote_interface_ip,
        "tailscale_disabled": vp.tailscale_disabled,
        "position": vp.position,
        "status": status or {"running": False, "pending_files": 0},
    }


@router.get("/tailscale-status")
async def get_tailscale_status(
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
):
    """Return the host's Tailscale identity for the VP card display.

    Surface-only — never blocks the UI on absence. Drives the VP card's
    "Tailscale IP / MagicDNS hostname / copy" pane when the per-VP toggle
    is on. Cert provisioning was removed (#1070 post-rip-out) because
    BambuStudio / OrcaSlicer's printer-MQTT trust path validates only
    against its bundled BBL CA, so an LE-signed cert is rejected
    regardless of hostname. The toggle is now informational; this route
    exposes the network identity users need to paste into the slicer.
    """
    from backend.app.services.virtual_printer.tailscale import tailscale_service

    status = await tailscale_service.get_status()
    return {
        "available": status.available,
        "hostname": status.hostname,
        "tailnet_name": status.tailnet_name,
        "fqdn": status.fqdn,
        "tailscale_ips": status.tailscale_ips,
        "error": status.error,
    }


@router.get("")
async def list_virtual_printers(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
):
    """List all virtual printers with status."""
    from backend.app.models.virtual_printer import VirtualPrinter
    from backend.app.services.virtual_printer import VIRTUAL_PRINTER_MODELS, virtual_printer_manager

    result = await db.execute(select(VirtualPrinter).order_by(VirtualPrinter.position, VirtualPrinter.id))
    vps = result.scalars().all()

    printers = []
    for vp in vps:
        instance = virtual_printer_manager.get_instance(vp.id)
        status = instance.get_status() if instance else {"running": False, "pending_files": 0}
        printers.append(await _vp_to_dict(vp, db, status))

    from backend.app.services.virtual_printer.manager import model_serial_families

    return {
        "printers": printers,
        "models": VIRTUAL_PRINTER_MODELS,
        # The serial family each model's VP gets, which tells apart models of
        # one name (H2C: O1C 094, O1C2 31B).
        "model_serial_prefixes": model_serial_families(),
    }


@router.post("", dependencies=[RequireAdmin()])
async def create_virtual_printer(
    body: VirtualPrinterCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    """Create a new virtual printer."""
    from backend.app.models.virtual_printer import VirtualPrinter
    from backend.app.services.virtual_printer import VIRTUAL_PRINTER_MODELS, virtual_printer_manager
    from backend.app.services.virtual_printer.manager import DEFAULT_VIRTUAL_PRINTER_MODEL

    # Validate mode
    if body.mode not in ("print_queue", "auto_queue", "file_manager", "proxy"):
        return json_error(400, "Invalid mode")

    # Validate model
    if body.model and body.model not in VIRTUAL_PRINTER_MODELS:
        return json_error(400, f"Invalid model. Must be one of: {', '.join(VIRTUAL_PRINTER_MODELS.keys())}")

    # Validate access code length
    if body.access_code and len(body.access_code) != 8:
        return json_error(400, "Access code must be exactly 8 characters")

    # Validation when enabling. Non-proxy VPs with a target printer derive their
    # access code from the target (the bridge forwards the slicer's auth bytes
    # through to the real printer, so the codes MUST match), so a separately
    # supplied access_code isn't required in that case.
    if body.enabled:
        if not body.bind_ip:
            return json_error(400, "Bind IP is required when enabling")
        if body.mode == "proxy":
            if not body.target_printer_id:
                return json_error(400, "Target printer is required for proxy mode")
        else:
            if not body.access_code and not body.target_printer_id:
                return json_error(400, "Access code is required when enabling")

    # In print_queue mode without auto-select (auto_queue toggle off) AND
    # without a target printer, auto_dispatch=True is unsafe — uploads have
    # nowhere to land automatically and would silently fall through to the
    # library. Force the operator to either pick a target or switch to
    # auto_queue / disable auto_dispatch.
    if body.mode == "print_queue" and body.auto_dispatch and not body.target_printer_id:
        return json_error(
            400,
            "Auto-dispatch in Queue mode requires a Target Printer. "
            "Pick a target, enable Auto-select printer, or turn Auto-dispatch off.",
        )

    # Validate proxy target printer exists
    target_printer = None
    if body.target_printer_id is not None:
        from backend.app.models.printer import Printer

        result = await db.execute(select(Printer).where(Printer.id == body.target_printer_id))
        target_printer = result.scalar_one_or_none()
        if not target_printer:
            return json_error(400, f"Printer with ID {body.target_printer_id} not found")

    # Force-inherit the access code from the target printer for non-proxy VPs, as
    # upstream does. It began because the camera passed the slicer's auth bytes
    # through to the real printer, so the codes had to match; the camera bridge
    # (N37) now signs the slicer in with the printer's own code, and the VP's own
    # MQTT and FTP check the code themselves. The UI renders the field read-only
    # when a target is set; this is the backstop for any non-UI client.
    effective_access_code = body.access_code
    if body.mode != "proxy" and target_printer is not None:
        effective_access_code = target_printer.access_code

    # Validate target folder exists (NULL is fine — means library root).
    if body.target_folder_id is not None:
        from backend.app.models.library import LibraryFolder

        result = await db.execute(select(LibraryFolder).where(LibraryFolder.id == body.target_folder_id))
        if not result.scalar_one_or_none():
            return json_error(400, f"Library folder with ID {body.target_folder_id} not found")

    # Validate bind_ip uniqueness (against all enabled VPs)
    if body.bind_ip:
        result = await db.execute(
            select(VirtualPrinter).where(
                VirtualPrinter.bind_ip == body.bind_ip,
                VirtualPrinter.enabled == True,  # noqa: E712
            )
        )
        if result.scalar_one_or_none():
            return json_error(400, f"Bind IP {body.bind_ip} is already in use")

    # Generate next serial suffix
    result = await db.execute(select(VirtualPrinter.serial_suffix).order_by(VirtualPrinter.id.desc()))
    last_suffix = result.scalar()
    if last_suffix:
        try:
            next_num = int(last_suffix) + 1
            new_suffix = str(next_num).zfill(9)
        except ValueError:
            new_suffix = "391800002"
    else:
        new_suffix = "391800001"

    # Get next position
    result = await db.execute(select(VirtualPrinter.position).order_by(VirtualPrinter.position.desc()))
    last_pos = result.scalar()
    next_pos = (last_pos or 0) + 1

    vp = VirtualPrinter(
        name=body.name,
        enabled=body.enabled,
        mode=body.mode,
        model=body.model
        or _resolve_printer_model(
            target_printer.model if target_printer and body.mode == "proxy" else None,
            target_printer.serial_number if target_printer else None,
        )
        or DEFAULT_VIRTUAL_PRINTER_MODEL,
        access_code=effective_access_code,
        nozzle_diameter=body.nozzle_diameter,
        nozzle_flow=body.nozzle_flow,
        target_printer_id=body.target_printer_id,
        target_folder_id=body.target_folder_id,
        auto_dispatch=body.auto_dispatch,
        queue_force_color_match=body.queue_force_color_match,
        gcode_injection=body.gcode_injection,
        save_ams_mapping=body.save_ams_mapping,
        send_to_library=body.send_to_library,
        bind_ip=body.bind_ip,
        remote_interface_ip=body.remote_interface_ip,
        tailscale_disabled=body.tailscale_disabled,
        serial_suffix=new_suffix,
        position=next_pos,
    )
    db.add(vp)
    await db.commit()
    await db.refresh(vp)

    logger.info("Created virtual printer: %s (id=%d)", vp.name, vp.id)

    # Sync services if enabled
    if body.enabled:
        try:
            await virtual_printer_manager.sync_from_db()
        except Exception as e:
            logger.error("Failed to start virtual printer after create: %s", e)

    return await _vp_to_dict(vp, db)


@router.get("/ca-certificate")
async def get_ca_certificate(
    _: User | None = Depends(_person_or_status_key),
):
    """Return the shared virtual-printer CA certificate (PEM) for slicer trust import.

    One CA is shared by every virtual printer — the user imports it into their
    slicer's trust store once. Only the public certificate is returned; the CA
    private key never leaves the backend. So anyone signed in may have it: the
    Connect slicer page offers it to every person (N37, upstream #3602).
    """
    from backend.app.services.virtual_printer import virtual_printer_manager
    from backend.app.services.virtual_printer.lifecycle import AdmissionClosed

    try:
        return virtual_printer_manager.get_ca_certificate_info()
    except AdmissionClosed as exc:
        return json_error(409, str(exc))
    except Exception as e:
        logger.error("Failed to obtain virtual printer CA certificate: %s", e)
        return json_error(500, "Could not generate the CA certificate")


@router.get("/ca-certificate/installer/{platform}")
async def get_ca_certificate_installer(
    platform: Literal["windows", "unix"],
    _: User | None = Depends(_person_or_status_key),
):
    """A script that adds the CA to Bambu Studio's and OrcaSlicer's ``printer.cer``.

    ``windows`` is a .cmd, ``unix`` a .sh for Linux and macOS. The CA is written
    into the script, which then needs no access to BamDude. Returns
    ``{"filename", "content"}``: only the public certificate, as ``/ca-certificate``.
    """
    from backend.app.services.virtual_printer import virtual_printer_manager
    from backend.app.services.virtual_printer.lifecycle import AdmissionClosed
    from backend.app.services.virtual_printer.slicer_cert_installer import build_slicer_cert_installer

    try:
        info = virtual_printer_manager.get_ca_certificate_info()
    except AdmissionClosed as exc:
        return json_error(409, str(exc))
    except Exception as e:
        logger.error("Failed to obtain virtual printer CA certificate: %s", e)
        return json_error(500, "Could not generate the CA certificate")
    installer = build_slicer_cert_installer(platform, info["pem"], info["fingerprint_sha256"])
    return {"filename": installer.filename, "content": installer.content}


@router.get("/my-access-code")
async def get_my_access_code(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """The signed-in person's own access code for the virtual printers (N37, upstream #1430).

    Typed into their slicer instead of a virtual printer's own code, it makes what they send
    theirs. Made on first use. Only for a person: an API key has no slicer. Whether the person may
    send to a virtual printer is asked at every sign-in (``user_codes.refusal``).
    """
    from backend.app.services.virtual_printer.user_codes import code_for

    user = await db.get(User, current_user.id)
    if user is None:
        return json_error(401, "Not authenticated")
    return {"code": await code_for(db, user)}


@router.post("/my-access-code")
async def renew_my_access_code(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Replace the signed-in person's access code; the old one stops working at once."""
    from backend.app.services.virtual_printer.user_codes import code_for

    user = await db.get(User, current_user.id)
    if user is None:
        return json_error(401, "Not authenticated")
    return {"code": await code_for(db, user, renew=True)}


CONNECT_INSTRUCTIONS_KEY = "virtual_printer_connect_instructions"


@router.get("/connect-info")
async def get_connect_info(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """What the signed-in person enters in their slicer to send to the virtual printers (N37, #3602).

    The administrator's instructions and the enabled virtual printers the person may sign in to
    with their own code -- the sign-in's own rule, ``user_codes.refusal``, so the page never lists
    one the sign-in would refuse. Only what the slicer asks for; never a virtual printer's own
    access code. Only for a person: an API key has no slicer.
    """
    from sqlalchemy.orm import selectinload

    from backend.app.api.routes.settings import get_setting
    from backend.app.models.printer import Printer
    from backend.app.models.virtual_printer import VirtualPrinter
    from backend.app.services.virtual_printer import VIRTUAL_PRINTER_MODELS, virtual_printer_manager
    from backend.app.services.virtual_printer.manager import DEFAULT_VIRTUAL_PRINTER_MODEL, _get_serial_for_model
    from backend.app.services.virtual_printer.user_codes import refusal

    instructions = await get_setting(db, CONNECT_INSTRUCTIONS_KEY) or ""
    user = (
        await db.execute(select(User).where(User.id == current_user.id).options(selectinload(User.groups)))
    ).scalar_one_or_none()
    if user is None:
        return json_error(401, "Not authenticated")
    vps = (
        (
            await db.execute(
                select(VirtualPrinter)
                .where(VirtualPrinter.enabled.is_(True))
                .order_by(VirtualPrinter.position, VirtualPrinter.id)
            )
        )
        .scalars()
        .all()
    )
    printers = []
    for vp in vps:
        if await refusal(db, user, mode=vp.mode, target_printer_id=vp.target_printer_id) is not None:
            continue
        model_code = vp.model or DEFAULT_VIRTUAL_PRINTER_MODEL
        target_name = None
        if vp.target_printer_id is not None:
            target_name = (
                await db.execute(select(Printer.name).where(Printer.id == vp.target_printer_id))
            ).scalar_one_or_none()
        instance = virtual_printer_manager.get_instance(vp.id)
        printers.append(
            {
                "id": vp.id,
                "name": vp.name,
                "mode": vp.mode,
                "model": model_code,
                "model_name": VIRTUAL_PRINTER_MODELS.get(model_code, model_code),
                "serial": _get_serial_for_model(model_code, vp.serial_suffix),
                # What the virtual printer advertises and its certificate names.
                "address": vp.remote_interface_ip or vp.bind_ip or "",
                "target_printer_name": target_name,
                "send_to_library": vp.send_to_library,
                "running": bool(instance and instance.is_running),
            }
        )
    return {"instructions": instructions, "printers": printers}


@router.get("/{vp_id}/diagnostic", response_model=VPDiagnosticResult)
async def diagnose_virtual_printer(
    vp_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
):
    """Run setup diagnostics for a virtual printer.

    Probes the VP's own bind IP and services so the user can self-diagnose the
    common "my virtual printer doesn't show up in the slicer" failures.
    """
    from backend.app.models.virtual_printer import VirtualPrinter
    from backend.app.services.virtual_printer import virtual_printer_manager
    from backend.app.services.virtual_printer.diagnostic import run_vp_diagnostic

    result = await db.execute(select(VirtualPrinter).where(VirtualPrinter.id == vp_id))
    vp = result.scalar_one_or_none()
    if not vp:
        return json_error(404, "Virtual printer not found")

    instance = virtual_printer_manager.get_instance(vp.id)
    return await run_vp_diagnostic(vp, instance)


@router.get("/{vp_id}")
async def get_virtual_printer(
    vp_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
):
    """Get a single virtual printer with status."""
    from backend.app.models.virtual_printer import VirtualPrinter
    from backend.app.services.virtual_printer import virtual_printer_manager

    result = await db.execute(select(VirtualPrinter).where(VirtualPrinter.id == vp_id))
    vp = result.scalar_one_or_none()
    if not vp:
        return json_error(404, "Virtual printer not found")

    instance = virtual_printer_manager.get_instance(vp.id)
    status = instance.get_status() if instance else {"running": False, "pending_files": 0}

    return await _vp_to_dict(vp, db, status)


@router.put("/{vp_id}", dependencies=[RequireAdmin()])
async def update_virtual_printer(
    vp_id: int,
    body: VirtualPrinterUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    """Update a virtual printer."""
    from backend.app.models.virtual_printer import VirtualPrinter
    from backend.app.services.virtual_printer import VIRTUAL_PRINTER_MODELS, virtual_printer_manager

    result = await db.execute(select(VirtualPrinter).where(VirtualPrinter.id == vp_id))
    vp = result.scalar_one_or_none()
    if not vp:
        return json_error(404, "Virtual printer not found")

    # Redact the plaintext access code before it reaches the DEBUG log — dumping
    # ``model_dump`` verbatim leaked it whenever a user saved a new code
    # (upstream Bambuddy v0.2.4.5). Not exploitable in the field (DEBUG is off by
    # default) but exactly the leak the no-secrets-in-logs rule exists to prevent.
    _logged_body = body.model_dump(exclude_unset=True)
    if "access_code" in _logged_body and _logged_body["access_code"]:
        _logged_body["access_code"] = "***"
    logger.debug(
        "Update VP %d: body=%s, current state: mode=%s, enabled=%s, access_code_set=%s, bind_ip=%s, target=%s",
        vp_id,
        _logged_body,
        vp.mode,
        vp.enabled,
        bool(vp.access_code),
        vp.bind_ip,
        vp.target_printer_id,
    )

    # Apply updates
    if body.name is not None:
        vp.name = body.name
    if body.mode is not None:
        if body.mode not in ("print_queue", "auto_queue", "file_manager", "proxy"):
            return json_error(400, "Invalid mode")
        vp.mode = body.mode
    if body.model is not None:
        if body.model not in VIRTUAL_PRINTER_MODELS:
            return json_error(400, f"Invalid model. Must be one of: {', '.join(VIRTUAL_PRINTER_MODELS.keys())}")
        vp.model = body.model
    if body.access_code is not None:
        if body.access_code and len(body.access_code) != 8:
            return json_error(400, "Access code must be exactly 8 characters")
        vp.access_code = body.access_code
    if body.nozzle_diameter is not None:
        vp.nozzle_diameter = body.nozzle_diameter
    if body.nozzle_flow is not None:
        vp.nozzle_flow = body.nozzle_flow
    if body.clear_target_printer:
        vp.target_printer_id = None
    elif body.target_printer_id is not None:
        from backend.app.models.printer import Printer

        result = await db.execute(select(Printer).where(Printer.id == body.target_printer_id))
        target_printer = result.scalar_one_or_none()
        if not target_printer:
            return json_error(400, f"Printer with ID {body.target_printer_id} not found")
        vp.target_printer_id = body.target_printer_id
        # Auto-inherit model from target printer in proxy mode (unless user explicitly set model)
        if body.model is None and vp.mode == "proxy" and target_printer.model:
            vp.model = (
                _resolve_printer_model(target_printer.model, target_printer.serial_number) or target_printer.model
            )
    if body.clear_target_folder:
        vp.target_folder_id = None
    elif body.target_folder_id is not None:
        from backend.app.models.library import LibraryFolder

        result = await db.execute(select(LibraryFolder).where(LibraryFolder.id == body.target_folder_id))
        if not result.scalar_one_or_none():
            return json_error(400, f"Library folder with ID {body.target_folder_id} not found")
        vp.target_folder_id = body.target_folder_id
    if body.auto_dispatch is not None:
        vp.auto_dispatch = body.auto_dispatch
    if body.queue_force_color_match is not None:
        vp.queue_force_color_match = body.queue_force_color_match
    if body.gcode_injection is not None:
        vp.gcode_injection = body.gcode_injection
    if body.save_ams_mapping is not None:
        vp.save_ams_mapping = body.save_ams_mapping
    if body.send_to_library is not None:
        vp.send_to_library = body.send_to_library
    if body.bind_ip is not None:
        vp.bind_ip = body.bind_ip
    if body.remote_interface_ip is not None:
        vp.remote_interface_ip = body.remote_interface_ip
    if body.tailscale_disabled is not None:
        vp.tailscale_disabled = body.tailscale_disabled

    # After all partial updates: validate the effective state. In print_queue
    # mode (auto_queue toggle off) without a Target Printer, auto_dispatch=True
    # is unsafe — uploads have nowhere to land automatically.
    if vp.mode == "print_queue" and vp.auto_dispatch and not vp.target_printer_id:
        return json_error(
            400,
            "Auto-dispatch in Queue mode requires a Target Printer. "
            "Pick a target, enable Auto-select printer, or turn Auto-dispatch off.",
        )

    # Auto-inherit model when switching to proxy mode with existing target printer
    if body.mode == "proxy" and body.model is None and body.target_printer_id is None and vp.target_printer_id:
        from backend.app.models.printer import Printer as PrinterModel

        result = await db.execute(select(PrinterModel).where(PrinterModel.id == vp.target_printer_id))
        existing_target = result.scalar_one_or_none()
        if existing_target and existing_target.model:
            vp.model = (
                _resolve_printer_model(existing_target.model, existing_target.serial_number) or existing_target.model
            )

    # Force-inherit the access code from the target printer for non-proxy VPs
    # (see create_virtual_printer). This runs after every patch (whether or not access_code or target were in
    # the body), so changing the target also resyncs the code, and an explicit
    # access_code submitted alongside a target is silently overridden.
    if vp.mode != "proxy" and vp.target_printer_id is not None:
        from backend.app.models.printer import Printer as PrinterModelAC

        result = await db.execute(select(PrinterModelAC).where(PrinterModelAC.id == vp.target_printer_id))
        target_for_ac = result.scalar_one_or_none()
        if target_for_ac is not None and vp.access_code != target_for_ac.access_code:
            vp.access_code = target_for_ac.access_code

    # Determine final enabled state
    explicitly_enabling = body.enabled is True
    new_enabled = body.enabled if body.enabled is not None else vp.enabled
    effective_mode = vp.mode

    if explicitly_enabling:
        # User is explicitly toggling on - enforce all requirements
        if not vp.bind_ip:
            logger.warning("Update VP %d rejected: no bind_ip", vp_id)
            return json_error(400, "Bind IP is required when enabling")
        # Validate bind_ip uniqueness (against all enabled VPs)
        existing = await db.execute(
            select(VirtualPrinter).where(
                VirtualPrinter.bind_ip == vp.bind_ip,
                VirtualPrinter.id != vp_id,
                VirtualPrinter.enabled == True,  # noqa: E712
            )
        )
        conflict = existing.scalar_one_or_none()
        if conflict:
            logger.warning(
                "Update VP %d rejected: bind_ip %s already in use by VP %d (enabled=%s, mode=%s)",
                vp_id,
                vp.bind_ip,
                conflict.id,
                conflict.enabled,
                conflict.mode,
            )
            return json_error(400, f"Bind IP {vp.bind_ip} is already in use by '{conflict.name}'")
        if effective_mode == "proxy":
            if not vp.target_printer_id:
                logger.warning("Update VP %d rejected: no target_printer_id for proxy mode", vp_id)
                return json_error(400, "Target printer is required for proxy mode")
        else:
            if not vp.access_code:
                logger.warning(
                    "Update VP %d rejected: no access_code for non-proxy enable (mode=%s)", vp_id, effective_mode
                )
                return json_error(400, "Access code is required when enabling")
    elif new_enabled and body.enabled is None:
        # VP is already enabled and user is changing other fields -
        # auto-disable if new state doesn't meet requirements
        if not vp.bind_ip:
            new_enabled = False
        elif effective_mode == "proxy":
            if not vp.target_printer_id:
                new_enabled = False
        else:
            if not vp.access_code:
                new_enabled = False

    vp.enabled = new_enabled

    await db.commit()
    await db.refresh(vp)

    logger.info("Updated virtual printer: %s (id=%d)", vp.name, vp.id)

    # Sync services
    virtual_printer_manager.mark_config_pending(vp.id)
    try:
        await virtual_printer_manager.sync_from_db()
    except Exception as e:
        logger.error("Failed to sync virtual printers after update: %s", e)

    instance = virtual_printer_manager.get_instance(vp.id)
    status = instance.get_status() if instance else {"running": False, "pending_files": 0}

    return await _vp_to_dict(vp, db, status)


@router.delete("/{vp_id}", dependencies=[RequireAdmin()])
async def delete_virtual_printer(
    vp_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    """Delete a virtual printer."""
    from sqlalchemy import delete as sql_delete

    from backend.app.models.virtual_printer import VirtualPrinter
    from backend.app.services.virtual_printer import virtual_printer_manager

    result = await db.execute(select(VirtualPrinter).where(VirtualPrinter.id == vp_id))
    vp = result.scalar_one_or_none()
    if not vp:
        return json_error(404, "Virtual printer not found")

    vp_name = vp.name

    deletion = virtual_printer_manager.begin_delete(vp_id)
    try:
        await virtual_printer_manager.remove_instance(vp_id)
        await db.execute(sql_delete(VirtualPrinter).where(VirtualPrinter.id == vp_id))
        await db.commit()
    except BaseException:
        virtual_printer_manager.finish_delete(vp_id, deletion, committed=False)
        raise
    virtual_printer_manager.finish_delete(vp_id, deletion, committed=True)

    logger.info("Deleted virtual printer: %s (id=%d)", vp_name, vp_id)

    # Resync remaining services
    try:
        await virtual_printer_manager.sync_from_db()
    except Exception as e:
        logger.error("Failed to sync virtual printers after delete: %s", e)

    result = {"detail": "Deleted", "id": vp_id}
    if virtual_printer_manager.has_owned_instance(vp_id):
        result.update(runtime_state="stopping", runtime_proven=False)
    return result
