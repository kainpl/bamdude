"""Printing a label on a printer attached to somebody's desktop, or on the farm's network.

A container cannot reach a USB printer, but the desktop process can reach the
container. So the server owns a queue and the bridge asks for work over plain
HTTP — there is no inbound connection to a desktop anywhere in this design, and
no device protocol here at all.

A network label printer (upstream #3612) is a device of the farm, like its 3D
printers: a person adds it here, and the server delivers its queue itself
(``services/label_sender``). A bridge can never speak for one — the poll and the
result report refuse a network printer's id and transport.

The subsystem is off by default. Every route in this module refuses with 409
while it is, because a queue nothing will ever drain is worse than an absent
feature: it looks like it is working.
"""

from __future__ import annotations

import base64
import io
import logging
import os

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes.settings import get_setting
from backend.app.core.auth import RequirePermission
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.label_device import LabelCassette, LabelDevice, LabelJob
from backend.app.models.label_template import LabelTemplate
from backend.app.models.user import User
from backend.app.schemas.label_device import (
    LabelCassetteIn,
    LabelCassetteOut,
    LabelDeviceOut,
    LabelDeviceReport,
    LabelDeviceUpdate,
    LabelJobCreate,
    LabelJobHandout,
    LabelJobOut,
    LabelJobPreview,
    LabelJobResult,
    LabelNetworkDeviceCreate,
    LabelNetworkMedia,
    LabelNetworkOptions,
)
from backend.app.services import label_network
from backend.app.services.inventory_service import spool_display_template
from backend.app.services.label_dispatch import (
    BRIDGE_REFUSED,
    build_contexts,
    claim_next_job,
    device_dots_per_mm,
    enqueue_jobs,
    render_job_png,
    render_options,
    resolve_cassette,
    resolve_template,
    upsert_device,
)
from backend.app.services.label_gate import draw, warning_headers
from backend.app.services.label_printers import brother_ql_media
from backend.app.services.label_printers.brother_ql import DEFAULT_PORT
from backend.app.services.label_template import fitting_ids

logger = logging.getLogger(__name__)

router = APIRouter(tags=["label-devices"])

#: How long a bridge waits before asking again when there was nothing for it.
POLL_INTERVAL_SECONDS = 5
#: And when the whole subsystem is switched off. Long, because the answer will
#: not change until somebody visits a settings page.
DISABLED_BACKOFF_SECONDS = 300


async def _require_subsystem(db: AsyncSession) -> None:
    enabled = (await get_setting(db, "device_labels_enabled") or "").lower() == "true"
    if not enabled:
        raise HTTPException(409, "device_labels_disabled")


async def _load_device(db: AsyncSession, device_id: int) -> LabelDevice:
    device = await db.get(LabelDevice, device_id)
    if device is None:
        raise HTTPException(404, f"Label device {device_id} not found")
    return device


async def _resolve_deeplink_base(request: Request, db: AsyncSession) -> str:
    """Where a label's QR points. Same order the PDF path uses, for the same
    reason: a phone scan should reach the install's public address.
    """
    external = (await get_setting(db, "external_url") or "").strip().rstrip("/")
    if external:
        return external
    env_url = (os.environ.get("APP_URL") or "").strip().rstrip("/")
    if env_url:
        return env_url
    return f"{request.url.scheme}://{request.url.netloc}"


async def _design_sizes(db: AsyncSession) -> list[tuple[int, float, float]]:
    rows = await db.execute(select(LabelTemplate.id, LabelTemplate.width_mm, LabelTemplate.height_mm))
    return [(row.id, row.width_mm, row.height_mm) for row in rows]


def _may_manage(user: User | None) -> bool:
    """A person with ``label_devices:manage`` (an API key is never shown a network address)."""
    return user is not None and user.has_permission(Permission.LABEL_DEVICES_MANAGE.value)


def _fitting(device: LabelDevice, designs: list[tuple[int, float, float]]) -> list[int] | None:
    """The designs this device takes: the network medium's, or the reported cassette's.
    ``None`` when it has said nothing to judge by."""
    if label_network.is_network(device):
        space = label_network.medium_of(device)
        return label_network.fitting_ids(designs, space) if space is not None else None
    if device.cassette_width_mm and device.cassette_height_mm:
        return fitting_ids(designs, device.cassette_width_mm, device.cassette_height_mm)
    return None


def _device_out(
    device: LabelDevice,
    designs: list[tuple[int, float, float]],
    queued: int = 0,
    *,
    show_address: bool = True,
) -> LabelDeviceOut:
    network = label_network.is_network(device)
    return LabelDeviceOut(
        id=device.id,
        installation_id=device.installation_id,
        driver=device.driver,
        model=device.model,
        protocol_version=device.protocol_version,
        transport=device.transport,
        # ⚠️ A network printer's address is for those who manage devices; the rest see
        # its name, model, media and state.
        address=device.address if (show_address or not network) else None,
        name=device.name,
        enabled=device.enabled,
        density=device.density,
        app_version=device.app_version,
        last_seen_at=device.last_seen_at,
        cassette_barcode=device.cassette_barcode,
        cassette_width_mm=device.cassette_width_mm,
        cassette_height_mm=device.cassette_height_mm,
        paper_state=device.paper_state,
        power_level=device.power_level,
        printer_reachable=device.printer_reachable,
        dots_per_mm=device_dots_per_mm(device),
        media=device.media,
        network=network,
        queued=queued,
        fitting_design_ids=_fitting(device, designs),
    )


def _job_out(job: LabelJob) -> LabelJobOut:
    return LabelJobOut(
        id=job.id,
        device_id=job.device_id,
        spool_id=job.spool_id,
        project_id=job.project_id,
        template_id=job.template_id,
        width_mm=job.width_mm,
        height_mm=job.height_mm,
        copies=job.copies,
        status=job.status,
        attempts=job.attempts,
        error=job.error,
        claimed_at=job.claimed_at,
        created_at=job.created_at,
    )


# ── Devices ──────────────────────────────────────────────────────────────────


@router.get("/label-devices", response_model=list[LabelDeviceOut])
async def list_devices(
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.LABEL_DEVICES_READ),
) -> list[LabelDeviceOut]:
    """Every bridge that has ever introduced itself, adopted or not.

    ⚠️ A device nobody has adopted is listed rather than hidden — it is exactly
    the row somebody needs to find in order to adopt it.
    """
    devices = (await db.execute(select(LabelDevice).order_by(LabelDevice.id))).scalars().all()
    counts = dict(
        (
            await db.execute(
                select(LabelJob.device_id, func.count(LabelJob.id))
                .where(LabelJob.status == "queued")
                .group_by(LabelJob.device_id)
            )
        ).all()
    )
    designs = await _design_sizes(db)
    show_address = _may_manage(user)
    return [_device_out(device, designs, counts.get(device.id, 0), show_address=show_address) for device in devices]


@router.get("/label-devices/network-options", response_model=LabelNetworkOptions)
async def network_options(
    _: User | None = RequirePermission(Permission.LABEL_DEVICES_READ),
) -> LabelNetworkOptions:
    """The models and media a network label printer can be set to."""
    return LabelNetworkOptions(
        models=list(brother_ql_media.MODELS),
        media=[LabelNetworkMedia(**row) for row in brother_ql_media.catalogue()],
        default_port=DEFAULT_PORT,
    )


def _checked_network_fields(address: str | None, model: str | None, media: str | None) -> dict[str, str]:
    """The network fields given, checked; 422 with the reason otherwise."""
    fields: dict[str, str] = {}
    try:
        if address is not None:
            host, port = label_network.parse_address(address)
            fields["address"] = label_network.format_address(host, port)
        if model is not None:
            fields["model"] = label_network.check_model(model)
        if media is not None:
            fields["media"] = label_network.check_media(media)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return fields


@router.post("/label-devices/network", response_model=LabelDeviceOut, status_code=201)
async def create_network_device(
    body: LabelNetworkDeviceCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.LABEL_DEVICES_MANAGE),
) -> LabelDeviceOut:
    """Add a label printer on the farm's network (Brother QL, TCP 9100).

    A person added it, so it is adopted at once; the server reaches it itself, and
    its id carries the ``net:`` mark no bridge may use.
    """
    fields = _checked_network_fields(body.address, body.model, body.media)
    device = LabelDevice(
        installation_id=label_network.new_installation_id(),
        driver=label_network.NETWORK_DRIVER,
        transport=label_network.NETWORK_TRANSPORT,
        name=(body.name or "").strip() or None,
        enabled=True,
        density=3,
        dots_per_mm=brother_ql_media.DOTS_PER_MM,
        printer_reachable=False,
        **fields,
    )
    db.add(device)
    await db.commit()
    await db.refresh(device)
    return _device_out(device, await _design_sizes(db))


@router.patch("/label-devices/{device_id}", response_model=LabelDeviceOut)
async def update_device(
    device_id: int,
    body: LabelDeviceUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.LABEL_DEVICES_MANAGE),
) -> LabelDeviceOut:
    """Adopt a device, name it, or set how dark it prints.

    ⚠️ Adopting is the whole point of this route. Everything else about a device
    is reported by the device; these three fields are the only ones a person
    owns, and enabling one is the decision that a machine on somebody's desk may
    receive our labels.
    """
    device = await _load_device(db, device_id)
    network_fields = (body.address, body.model, body.media)
    if any(value is not None for value in network_fields) and not label_network.is_network(device):
        raise HTTPException(422, "Only a network label printer has its address, model and media set here")
    for key, value in _checked_network_fields(*network_fields).items():
        setattr(device, key, value)
    if body.name is not None:
        device.name = body.name.strip() or None
    if body.enabled is not None:
        device.enabled = body.enabled
    if body.density is not None:
        device.density = body.density
    await db.commit()
    await db.refresh(device)
    if label_network.is_network(device) and device.enabled:
        from backend.app.services.label_sender import label_sender

        label_sender.wake()
    return _device_out(device, await _design_sizes(db))


@router.delete("/label-devices/{device_id}", status_code=204, response_model=None)
async def delete_device(
    device_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.LABEL_DEVICES_MANAGE),
) -> None:
    """Forget a device and its queue.

    ⚠️ A bridge still running will introduce itself again on its next poll, as a
    new, unadopted row — which is the point: this is how you un-adopt something,
    not how you make it go away.
    """
    device = await _load_device(db, device_id)
    await db.delete(device)
    await db.commit()


# ── Jobs ─────────────────────────────────────────────────────────────────────


@router.post("/label-jobs", response_model=list[LabelJobOut], status_code=201)
async def create_jobs(
    body: LabelJobCreate,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.LABEL_JOBS_CREATE),
) -> list[LabelJobOut]:
    """Draw a label for each spool and queue it for this device."""
    await _require_subsystem(db)

    device = await _load_device(db, body.device_id)
    if not device.enabled:
        raise HTTPException(
            409,
            f"'{device.name or device.installation_id}' has not been adopted – enable it before printing to it",
        )

    spec = await resolve_template(db, device, body.template_id)

    deeplink_base = await _resolve_deeplink_base(request, db)
    naming = await spool_display_template(db)
    contexts = await build_contexts(db, body.spools, deeplink_base=deeplink_base, naming_template=naming)

    jobs, warnings = await enqueue_jobs(
        db,
        device=device,
        spec=spec,
        contexts=contexts,
        spool_ids=[entry.id for entry in body.spools],
        template_id=body.template_id,
        copies=body.copies,
        user_id=user.id if user else None,
    )
    if warnings:
        response.headers.update(warning_headers(warnings))
    return [_job_out(job) for job in jobs]


@router.post("/label-jobs/preview")
async def preview_job(
    body: LabelJobPreview,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.LABEL_JOBS_CREATE),
) -> StreamingResponse:
    """The same picture the device would get, without queueing anything.

    Rendered by the same code at the same resolution — a preview drawn any other
    way would be a second implementation of the label, and it would disagree.
    """
    await _require_subsystem(db)

    device = await _load_device(db, body.device_id)
    spec = await resolve_template(db, device, body.template_id)

    deeplink_base = await _resolve_deeplink_base(request, db)
    naming = await spool_display_template(db)
    contexts = await build_contexts(db, [body.spool], deeplink_base=deeplink_base, naming_template=naming)

    png, warnings = await draw(render_job_png, spec, contexts[0], **render_options(spec, device))
    headers = {"Content-Length": str(len(png)), "Cache-Control": "no-store"}
    if warnings:
        headers.update(warning_headers(warnings))
    return StreamingResponse(io.BytesIO(png), media_type="image/png", headers=headers)


@router.post("/label-devices/{device_id}/test", response_model=LabelJobOut, status_code=201)
async def test_network_device(
    device_id: int,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.LABEL_DEVICES_MANAGE),
) -> LabelJobOut:
    """A small test label on a network printer, through the same queue as every label.

    Its outcome is the job's: a printer that is off, has its cover open or holds other
    tape says so there. No transaction is held while the server talks to the printer.
    """
    await _require_subsystem(db)
    device = await _load_device(db, device_id)
    if not label_network.is_network(device):
        raise HTTPException(
            409, "A test label is printed here only on a network label printer – use the design editor's test print"
        )
    if not device.enabled:
        raise HTTPException(
            409,
            f"'{device.name or device.installation_id}' has not been adopted – enable it before printing to it",
        )
    space = label_network.medium_of(device)
    if space is None:
        raise HTTPException(409, "This label printer has no media set – choose its tape in Settings")
    png, _warnings = await draw(label_network.render_sample, device.model or "", space.tape)
    job = LabelJob(
        device_id=device.id,
        spool_id=None,
        template_id=None,
        width_mm=round(space.width_mm, 1),
        height_mm=round(space.length_mm or label_network.SAMPLE_LENGTH_MM, 1),
        copies=1,
        image_png=png,
        status="queued",
        created_by=user.id if user else None,
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)
    from backend.app.services.label_sender import label_sender

    label_sender.wake()
    return _job_out(job)


@router.get("/label-jobs", response_model=list[LabelJobOut])
async def list_jobs(
    device_id: int | None = None,
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.LABEL_DEVICES_READ),
) -> list[LabelJobOut]:
    """What is queued, printing, done or broken. Newest first."""
    query = select(LabelJob).order_by(LabelJob.id.desc()).limit(max(1, min(limit, 200)))
    if device_id is not None:
        query = query.where(LabelJob.device_id == device_id)
    return [_job_out(job) for job in (await db.execute(query)).scalars().all()]


@router.delete("/label-jobs/{job_id}", status_code=204, response_model=None)
async def cancel_job(
    job_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.LABEL_JOBS_CREATE),
) -> None:
    """Take a job out of the queue.

    ⚠️ Only while it is still queued. Once a device has claimed it the paper is
    already moving, and a row deleted from under a bridge that is about to
    report on it turns one wasted label into a confusing error.
    """
    job = await db.get(LabelJob, job_id)
    if job is None:
        raise HTTPException(404, f"Label job {job_id} not found")
    if job.status != "queued":
        raise HTTPException(409, f"job {job_id} is already {job.status} and can no longer be cancelled")
    await db.delete(job)
    await db.commit()


# ── The cassette catalogue ───────────────────────────────────────────────────


@router.get("/label-cassettes", response_model=list[LabelCassetteOut])
async def list_cassettes(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.LABEL_DEVICES_READ),
) -> list[LabelCassetteOut]:
    rows = (await db.execute(select(LabelCassette).order_by(LabelCassette.barcode))).scalars().all()
    return [
        LabelCassetteOut(id=row.id, barcode=row.barcode, width_mm=row.width_mm, height_mm=row.height_mm, name=row.name)
        for row in rows
    ]


@router.put("/label-cassettes/{barcode}", response_model=LabelCassetteOut)
async def teach_cassette(
    barcode: str,
    body: LabelCassetteIn,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.LABEL_DEVICES_MANAGE),
) -> LabelCassetteOut:
    """Say how big the stock with this barcode is.

    ⚠️ **Taught, never fetched.** A self-hosted install does not quietly send
    consumable identifiers to a vendor's cloud to find this out. The person
    holding the cassette can read the box.

    Teaching a barcode does not retro-fix devices that already reported it —
    they resolve it on their next poll, which is seconds away.
    """
    row = (await db.execute(select(LabelCassette).where(LabelCassette.barcode == barcode))).scalar_one_or_none()
    if row is None:
        row = LabelCassette(barcode=barcode)
        db.add(row)
    row.width_mm = body.width_mm
    row.height_mm = body.height_mm
    row.name = (body.name or "").strip() or None
    await db.commit()
    await db.refresh(row)
    return LabelCassetteOut(
        id=row.id, barcode=row.barcode, width_mm=row.width_mm, height_mm=row.height_mm, name=row.name
    )


@router.delete("/label-cassettes/{barcode}", status_code=204, response_model=None)
async def forget_cassette(
    barcode: str,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.LABEL_DEVICES_MANAGE),
) -> None:
    row = (await db.execute(select(LabelCassette).where(LabelCassette.barcode == barcode))).scalar_one_or_none()
    if row is None:
        raise HTTPException(404, f"No cassette taught for barcode {barcode}")
    await db.delete(row)
    await db.commit()


# ── The poll ─────────────────────────────────────────────────────────────────


@router.post("/label-devices/poll", response_model=None)
async def poll(
    report: LabelDeviceReport,
    response: Response,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.LABEL_DEVICES_POLL),
) -> LabelJobHandout | Response:
    """One request carries the device's state up and at most one job down.

    ⚠️ **The server sets the cadence**, through ``Retry-After`` on every answer
    — including the refusals. An administrator can slow a chatty bridge down
    from where they already are instead of walking to the machine, and a bridge
    that has just been handed work is told to come straight back, so a batch of
    ten labels drains at printer speed rather than one per poll interval.

    There is no long poll. Holding a request open for a desktop that may be
    asleep buys latency at the cost of a connection per device, forever.
    """
    enabled = (await get_setting(db, "device_labels_enabled") or "").lower() == "true"
    if not enabled:
        return Response(
            status_code=409,
            content='{"detail":"device_labels_disabled"}',
            media_type="application/json",
            headers={"Retry-After": str(DISABLED_BACKOFF_SECONDS)},
        )

    # ⚠️ A bridge never speaks for a network printer (its id mark or its transport);
    # ``upsert_device`` refuses a stored network row as well.
    if label_network.is_network_report(report):
        raise HTTPException(403, BRIDGE_REFUSED, headers={"Retry-After": str(DISABLED_BACKOFF_SECONDS)})

    barcode = report.cassette.barcode if report.cassette else None
    cassette = await resolve_cassette(db, barcode)
    device = await upsert_device(db, report, cassette=cassette)

    # ⚠️ A device nobody adopted still gets a 204 rather than a 403. "Alive and
    # waiting for approval" has to be distinguishable from "gone", and the way
    # it stays distinguishable is that the poll keeps succeeding.
    if not device.enabled:
        response.headers["Retry-After"] = str(POLL_INTERVAL_SECONDS)
        return Response(status_code=204, headers={"Retry-After": str(POLL_INTERVAL_SECONDS)})

    # ⚠️ 0 means the printer says it is out of paper; None means it did not say.
    # Paper is a ten-second fix, so the job waits rather than failing — but a
    # device that reports nothing must not be starved by our own caution.
    if report.paper_state == 0 or not report.printer_reachable:
        return Response(status_code=204, headers={"Retry-After": str(POLL_INTERVAL_SECONDS)})

    job = await claim_next_job(db, device.id)
    if job is None:
        return Response(status_code=204, headers={"Retry-After": str(POLL_INTERVAL_SECONDS)})

    response.headers["Retry-After"] = "0"
    return LabelJobHandout(
        job_id=job.id,
        image_png=base64.b64encode(job.image_png).decode("ascii"),
        width_px=round(job.width_mm * device_dots_per_mm(device)),
        height_px=round(job.height_mm * device_dots_per_mm(device)),
        width_mm=job.width_mm,
        height_mm=job.height_mm,
        copies=job.copies,
        density=device.density,
    )


@router.post("/label-devices/jobs/{job_id}/result", status_code=204, response_model=None)
async def report_result(
    job_id: int,
    body: LabelJobResult,
    installation_id: str,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.LABEL_DEVICES_POLL),
) -> None:
    """What happened to a claimed job.

    ⚠️ Resolved by device **and** id together, so a bridge asking about a job
    that belongs to another device gets a 404 rather than a permission error —
    the latter would confirm that the job exists, which is more than the caller
    is entitled to know.
    """
    if installation_id.startswith(label_network.NETWORK_ID_PREFIX):
        raise HTTPException(403, BRIDGE_REFUSED)
    device = (
        await db.execute(select(LabelDevice).where(LabelDevice.installation_id == installation_id))
    ).scalar_one_or_none()
    if device is None:
        raise HTTPException(404, f"Label job {job_id} not found")
    # A network printer's outcome is the server's own send to write, never a bridge's.
    if label_network.is_network(device):
        raise HTTPException(403, BRIDGE_REFUSED)

    job = (
        await db.execute(select(LabelJob).where(LabelJob.id == job_id, LabelJob.device_id == device.id))
    ).scalar_one_or_none()
    if job is None:
        raise HTTPException(404, f"Label job {job_id} not found")

    # ⚠️ A report on a job that is no longer claimed is accepted quietly rather
    # than refused. The sweeper may have requeued it while the bridge was
    # printing it perfectly well, and answering 409 to a device that just did
    # the work would leave it retrying something that already came out.
    if job.parcel_token and job.status != "claimed":
        return
    if body.ok:
        job.status = "printed"
        job.error = None
    else:
        job.status = "failed"
        job.error = (body.error or "").strip() or "the device did not say why"
    await db.commit()
