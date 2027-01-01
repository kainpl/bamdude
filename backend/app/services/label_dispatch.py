"""Turning spools into queued pictures for a label device.

The rendering itself belongs to ``label_raster``; the placeholder values belong
to ``label_context``. What lives here is the part neither of them can answer:
which design, at what size, and whether the paper currently in the printer can
take it.

A device is a bridge-attached printer (the bridge reports its cassette and polls
for work) or a network printer (``services/label_network``: a person sets its
medium, ``services/label_sender`` delivers). Both go through these functions; the
medium and the resolution are the device's.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.label_device import LabelCassette, LabelDevice, LabelJob
from backend.app.models.label_template import LabelTemplate
from backend.app.models.spool import Spool
from backend.app.schemas.label_device import LabelDeviceReport, LabelSpoolEntry
from backend.app.services import label_network
from backend.app.services.label_context import spool_context
from backend.app.services.label_gate import checked_picture, checked_subject, design_of, draw
from backend.app.services.label_printers.brother_ql_media import MAX_JOB_LABELS, MAX_JOB_LENGTH_MM
from backend.app.services.label_raster import render_template_png
from backend.app.services.label_template import FIT_TOLERANCE_MM, LabelTemplateSpec, fits_within, resolve

logger = logging.getLogger(__name__)

#: 203 dpi: most Niimbots a bridge speaks to, and what a new row starts from. The resolution
#: is the device's own (``LabelDevice.dots_per_mm``, m305): ``reported_dots_per_mm``.
DOTS_PER_MM = 8.0
_DPI = 203
#: The models a bridge up to 0.2.3 prints on without saying their resolution, by its own
#: name for them. A later bridge reports ``dpi`` and needs no entry here.
_DPI_BY_MODEL = {"M2_H": 300}


def device_dots_per_mm(device: LabelDevice) -> float:
    """The resolution this device prints at."""
    return float(device.dots_per_mm or DOTS_PER_MM)


def reported_dots_per_mm(report: LabelDeviceReport) -> float | None:
    """The resolution a bridge's report gives its printer, or None when it says nothing of it.

    ⚠️ None keeps what the row holds: a printer that is switched off reports no model, and
    a label queued meanwhile must still be drawn for the head it will be printed with.
    """
    dpi = report.dpi or (_DPI_BY_MODEL.get(report.model, _DPI) if report.model else None)
    if dpi is None:
        return None
    return DOTS_PER_MM if dpi == _DPI else dpi / 25.4


#: A bridge naming a network printer, or a network printer's own mark.
BRIDGE_REFUSED = "A network label printer is not reached through a bridge"

#: How stale ``last_seen_at`` may get before a poll bothers to write it.
#: ⚠️ Polling every few seconds must not mean a database write every few seconds
#: forever. Nobody needs five-second resolution on "last seen".
_LAST_SEEN_THROTTLE_SECONDS = 30


def _now() -> datetime:
    """⚠️ UTC, naive. Every timestamp in this database is UTC, and comparing one
    against a local clock has raised a false alarm here before.
    """
    return datetime.now(UTC).replace(tzinfo=None)


def _spec_of(row: LabelTemplate) -> LabelTemplateSpec:
    return design_of(row)


async def resolve_cassette(db: AsyncSession, barcode: str | None) -> tuple[float, float] | None:
    """What size the stock with this barcode is, if anybody has said.

    ⚠️ **No call to any vendor cloud.** A self-hosted install does not quietly
    send consumable identifiers to a third party; the catalogue is taught by the
    person holding the cassette.
    """
    if not barcode:
        return None
    row = (await db.execute(select(LabelCassette).where(LabelCassette.barcode == barcode))).scalar_one_or_none()
    if row is None:
        return None
    return row.width_mm, row.height_mm


def assert_fits(spec: LabelTemplateSpec, device: LabelDevice) -> None:
    """Refuse a design larger than the stock this printer says is loaded.

    ⚠️ Shared with the test-print path on purpose. A test that skipped this
    would succeed where the real print refuses, which is the opposite of what a
    test print is for.

    A device that has reported no cassette is not judged: the gate cannot rule
    on what it has not been told, and refusing there would let one un-taught
    barcode block printing entirely.

    A network printer is judged against its medium's printable area, as drawn or
    turned (``label_network.placement``), with the medium's own slack.
    """
    if label_network.is_network(device):
        space = _network_medium(device)
        if label_network.placement(spec.width_mm, spec.height_mm, space) is not None:
            return
        if space.length_mm is None:
            raise HTTPException(
                422,
                {
                    "error": "design_does_not_fit",
                    "message": f"'{spec.name}' is {spec.width_mm:g} x {spec.height_mm:g} mm and fits neither way "
                    f"across the {space.width_mm:.1f} mm the {space.tape} tape prints",
                },
            )
        raise HTTPException(
            422,
            {
                "error": "design_does_not_fit",
                "message": f"'{spec.name}' is {spec.width_mm:g} x {spec.height_mm:g} mm and does not fit the "
                f"{space.width_mm:.1f} x {space.length_mm:.1f} mm the {space.tape} labels print",
            },
        )
    if not (device.cassette_width_mm and device.cassette_height_mm):
        return
    width, height = device.cassette_width_mm, device.cassette_height_mm
    if not fits_within(spec.width_mm, spec.height_mm, width, height):
        raise HTTPException(
            422,
            f"'{spec.name}' is {spec.width_mm:g} x {spec.height_mm:g} mm and does not fit the "
            f"{width:g} x {height:g} mm stock loaded in this printer",
        )


def _network_medium(device: LabelDevice) -> label_network.Medium:
    space = label_network.medium_of(device)
    if space is None:
        raise HTTPException(409, "This label printer has no media set – choose its tape in Settings")
    return space


def _pick_for_medium(rows: list[LabelTemplate], space: label_network.Medium) -> LabelTemplate | None:
    """A design for a request that names none, on a network printer's medium.

    The designs that fit, as drawn or turned; one somebody made before a built-in,
    then the largest (it is the one drawn for this medium; a smaller one would leave
    the rest blank), then the name.
    """
    fitting = [row for row in rows if label_network.placement(row.width_mm, row.height_mm, space) is not None]
    if not fitting:
        return None
    fitting.sort(key=lambda row: (row.builtin_key is not None, -(row.width_mm * row.height_mm), row.name))
    return fitting[0]


async def resolve_template(
    db: AsyncSession,
    device: LabelDevice,
    template_id: int | None,
    *,
    subject: str = "spool",
) -> LabelTemplateSpec:
    """Which design to draw, checked against the paper that is actually loaded.

    ⚠️ **The template is the truth and the cassette is the gate.** The design
    states its size in millimetres and is printed at exactly that size — never
    scaled to fit. Fractional scaling of a 1-bit raster destroys the bar-width
    ratios a scanner reads by, and the failure is silent: the label looks fine
    and simply will not scan.

    So a design larger than the loaded stock is refused, with both sizes in the
    message, and a request that names no design gets one that matches the
    cassette. If nothing matches, that is also a refusal — printing a guess onto
    somebody's stock is worse than asking.

    Only ``subject``'s designs are candidates, and a named design of another
    subject is refused (G04 · N30): an order design on a spool fills nothing.
    """
    cassette = (
        (device.cassette_width_mm, device.cassette_height_mm)
        if device.cassette_width_mm and device.cassette_height_mm
        else None
    )

    if template_id is not None:
        row = await db.get(LabelTemplate, template_id)
        if row is None:
            raise HTTPException(404, f"Label template {template_id} not found")
        spec = checked_subject(_spec_of(row), subject)
        assert_fits(spec, device)
        return spec

    candidates = list((await db.execute(select(LabelTemplate).where(LabelTemplate.subject == subject))).scalars().all())
    if label_network.is_network(device):
        space = _network_medium(device)
        picked = _pick_for_medium(candidates, space)
        if picked is None:
            raise HTTPException(
                422,
                f"No label design fits the {space.tape} media of this printer – make one that size, "
                "or name a template_id that fits",
            )
        return _spec_of(picked)

    if cassette is None:
        raise HTTPException(
            422,
            "This printer has not reported what stock is loaded, so there is nothing to pick a design "
            "against – name a template_id, or teach the cassette barcode its size",
        )

    width, height = cassette
    fitting = [
        row
        for row in candidates
        if abs(row.width_mm - width) <= FIT_TOLERANCE_MM and abs(row.height_mm - height) <= FIT_TOLERANCE_MM
    ]
    if not fitting:
        raise HTTPException(
            422,
            f"No label design is {width:g} x {height:g} mm, which is what this printer has loaded – "
            "make one that size, or name a template_id that fits",
        )
    # A design somebody made beats a built-in of the same size: if they went to
    # the trouble of drawing one for this stock, that is the one they mean.
    fitting.sort(key=lambda row: (row.builtin_key is not None, row.name))
    return _spec_of(fitting[0])


async def build_contexts(
    db: AsyncSession,
    entries: list[LabelSpoolEntry],
    *,
    deeplink_base: str,
    naming_template: str,
) -> list[dict[str, str]]:
    """Placeholder values for each spool, in the order they were asked for.

    Shared with the PDF path on purpose — a device label and a printed one must
    say the same thing about the same spool, and two builders is how they stop.
    """
    requested = [entry.id for entry in entries]
    overrides = {entry.id: entry.display_name for entry in entries}

    spools = (await db.execute(select(Spool).where(Spool.id.in_(requested)))).scalars().all()
    by_id = {spool.id: spool for spool in spools}
    missing = [sid for sid in requested if sid not in by_id]
    if missing:
        raise HTTPException(404, f"Spool(s) not found: {missing}")

    contexts = []
    for sid in requested:
        override = (overrides.get(sid) or "").strip()
        context = spool_context(by_id[sid], deeplink_base=deeplink_base, display_name=override or None)
        if not override and naming_template:
            composed = resolve(naming_template, context).strip()
            if composed:
                context = {**context, "display_name": composed}
        contexts.append(context)
    return contexts


def render_job_png(
    spec: LabelTemplateSpec,
    context: dict[str, str],
    *,
    dots_per_mm: float = DOTS_PER_MM,
    media: str | None = None,
) -> tuple[bytes, list[str]]:
    """The picture a device is sent: at the device's resolution, and for a network
    printer placed on its medium (turned if that is how it fits, centred)."""
    if media is not None:
        return label_network.render_for_medium(spec, context, tape=media)
    return render_template_png(spec, context, dots_per_mm=dots_per_mm)


def render_options(spec: LabelTemplateSpec, device: LabelDevice) -> dict[str, object]:
    """``render_job_png``'s keywords for this design on this device, as plain values for the draw thread.

    ⚠️ A bridge states its printer's resolution, so the picture it asks for is bounded
    here, where every door that draws for a device passes. At 203 dpi the largest design
    is exactly the bound; at a higher one it is past it.
    """
    if label_network.is_network(device):
        return {"media": _network_medium(device).tape}
    dots_per_mm = device_dots_per_mm(device)
    checked_picture(spec, dots_per_mm)
    return {"dots_per_mm": dots_per_mm}


def assert_job_size(spec: LabelTemplateSpec, device: LabelDevice, labels: int) -> None:
    """A network printer takes at most 100 labels and 4 m of tape per request (upstream).

    A bridge drains its queue one label at a time and keeps its own pace; a network
    printer is fed a whole request by the server, so a request is bounded.
    """
    if not label_network.is_network(device):
        return
    space = _network_medium(device)
    turn = label_network.placement(spec.width_mm, spec.height_mm, space) or "as_drawn"
    length = labels * label_network.label_length_mm(spec.width_mm, spec.height_mm, space, turn)
    if labels > MAX_JOB_LABELS:
        raise HTTPException(422, f"At most {MAX_JOB_LABELS} labels per request – {labels} were asked")
    if length > MAX_JOB_LENGTH_MM:
        raise HTTPException(
            422,
            f"At most {MAX_JOB_LENGTH_MM / 1000:g} m of tape per request – this one needs {length / 1000:.1f} m",
        )


async def enqueue_jobs(
    db: AsyncSession,
    *,
    device: LabelDevice,
    spec: LabelTemplateSpec,
    contexts: list[dict[str, str]],
    spool_ids: list[int | None],
    template_id: int | None,
    copies: int,
    user_id: int | None,
    project_ids: list[int | None] | None = None,
) -> tuple[list[LabelJob], list[str]]:
    """One queued job per spool – or per order (``project_ids``, G04 · N30) –
    each carrying its finished picture.

    ⚠️ Drawn here, not when the device comes for it. The queue can sit for hours
    on a desktop that is switched off, and the label that comes out has to be
    the one the operator looked at.

    A network printer's queue is woken once the jobs are committed.
    """
    if device.driver == "windows-queue":
        raise HTTPException(409, "Use the parcel print profile for this desktop queue.")
    assert_job_size(spec, device, len(contexts) * copies)
    options = render_options(spec, device)
    jobs: list[LabelJob] = []
    warnings: list[str] = []
    orders = project_ids if project_ids is not None else [None] * len(contexts)
    for spool_id, project_id, context in zip(spool_ids, orders, contexts, strict=True):
        png, found = await draw(render_job_png, spec, context, **options)
        for warning in found:
            if warning not in warnings:
                warnings.append(warning)
        job = LabelJob(
            device_id=device.id,
            spool_id=spool_id,
            project_id=project_id,
            template_id=template_id,
            width_mm=spec.width_mm,
            height_mm=spec.height_mm,
            copies=copies,
            image_png=png,
            status="queued",
            created_by=user_id,
        )
        db.add(job)
        jobs.append(job)

    await db.commit()
    for job in jobs:
        await db.refresh(job)
    if label_network.is_network(device):
        from backend.app.services.label_sender import label_sender

        label_sender.wake()
    return jobs, warnings


__all__ = [
    "DOTS_PER_MM",
    "assert_fits",
    "assert_job_size",
    "build_contexts",
    "claim_next_job",
    "device_dots_per_mm",
    "enqueue_jobs",
    "render_job_png",
    "render_options",
    "reported_dots_per_mm",
    "resolve_cassette",
    "resolve_template",
    "upsert_device",
]


async def upsert_device(
    db: AsyncSession,
    report: LabelDeviceReport,
    *,
    cassette: tuple[float, float] | None,
) -> LabelDevice:
    """Find or create the row this bridge is talking about, and refresh it.

    ⚠️ **A new device is never enabled.** The bridge authenticated, which proves
    it is a bridge — not that the printer behind it should be given our labels.
    Adoption is a person's act.

    ⚠️ **The write throttle is on the clock, not on the content.** Comparing
    before writing is what keeps a five-second poll from being a five-second
    write loop; checking the content too is what keeps a cassette swap, or a
    printer going away, from waiting out the throttle before anyone can see it.
    """
    device = (
        await db.execute(select(LabelDevice).where(LabelDevice.installation_id == report.installation_id))
    ).scalar_one_or_none()
    # ⚠️ A bridge never speaks for a network printer: what it reports is never
    # written into one (the poll refuses first; this is the second fence).
    if label_network.is_network_report(report) or (device is not None and label_network.is_network(device)):
        raise HTTPException(403, BRIDGE_REFUSED)

    barcode = report.cassette.barcode if report.cassette else None
    width, height = cassette if cassette else (None, None)
    if report.installation_id.startswith("win:") or report.driver == "windows-queue" or report.transport == "windows":
        import re

        if not (
            re.fullmatch(r"win:[a-f0-9]{32}:[a-f0-9]{24}", report.installation_id)
            and report.driver == "windows-queue"
            and report.transport == "windows"
            and report.protocol_version == 2
            and report.sheet in ("101", "A4", "A3")
            and report.dpi in (203, 300)
            and report.model
            and len(report.model) <= 64
            and report.printable_width_mm
            and report.printable_height_mm
            and report.cassette is None
        ):
            raise HTTPException(422, "Incomplete Windows queue capabilities.")
        barcode = report.sheet
        width, height = report.printable_width_mm, report.printable_height_mm
        if device and (
            device.driver != report.driver
            or device.model != report.model
            or device.cassette_barcode != barcode
            or device.cassette_width_mm != width
            or device.cassette_height_mm != height
            or round(device_dots_per_mm(device) * 25.4) != report.dpi
        ):
            raise HTTPException(409, "Adopt changed media or a different Windows queue with a new identifier.")

    reported = {
        "driver": report.driver,
        "model": report.model,
        "protocol_version": report.protocol_version,
        "transport": report.transport,
        "address": report.address,
        "app_version": report.app_version,
        "paper_state": report.paper_state,
        "power_level": report.power_level,
        "printer_reachable": report.printer_reachable,
        "cassette_barcode": barcode,
        "cassette_width_mm": width,
        "cassette_height_mm": height,
    }
    dots_per_mm = reported_dots_per_mm(report)
    if dots_per_mm is not None:
        reported["dots_per_mm"] = dots_per_mm

    if device is None:
        device = LabelDevice(installation_id=report.installation_id, enabled=False, last_seen_at=_now(), **reported)
        db.add(device)
        await db.commit()
        await db.refresh(device)
        logger.info("label bridge %s introduced itself (%s)", report.installation_id, report.model or "unknown model")
        return device

    changed = any(getattr(device, key) != value for key, value in reported.items())
    stale = device.last_seen_at is None or device.last_seen_at < _now() - timedelta(seconds=_LAST_SEEN_THROTTLE_SECONDS)
    if changed or stale:
        for key, value in reported.items():
            setattr(device, key, value)
        device.last_seen_at = _now()
        await db.commit()
        await db.refresh(device)
    return device


async def claim_next_job(db: AsyncSession, device_id: int) -> LabelJob | None:
    """Hand out the oldest queued job for this device, exactly once.

    ⚠️ One UPDATE guarded on the status it expects to find, acting on the row
    count. A bridge that retries a request whose response it never saw must not
    be given the same job twice, and a SELECT-then-UPDATE has a window where it
    would be.
    """
    oldest = (
        select(LabelJob.id)
        .where(LabelJob.device_id == device_id, LabelJob.status == "queued")
        .order_by(LabelJob.id)
        .limit(1)
        .scalar_subquery()
    )
    result = await db.execute(
        update(LabelJob)
        .where(LabelJob.id == oldest, LabelJob.status == "queued")
        .values(status="claimed", claimed_at=_now())
        .returning(LabelJob.id)
    )
    row = result.first()
    await db.commit()
    if row is None:
        return None
    return (await db.execute(select(LabelJob).where(LabelJob.id == row[0]))).scalar_one()
