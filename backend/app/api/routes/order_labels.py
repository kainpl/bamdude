"""Order labels: a PDF, pictures, or a label printer (G04 · N30, upstream #3655).

The label on the bag or box an order's finished parts go in – printed from the order's header,
an order card's menu or a selection of orders, through the same designs, sheets, renderer and
device queue a spool label uses. A design names its subject (``label_templates.subject``), and
only order designs draw here.

⚠️ **The order's right, then the queue's.** Reading an order's label is reading the order
(``orders:read``, at the route); sending one to a label printer asks ``label_jobs:create`` as
well, through ``_workshop_rights.ensure`` – an API key answers for its scope and its owner as
at any gate. What the label says is ``services/order_labels``' business: what the order page
shows the person printing it, no more.
"""

from __future__ import annotations

import io
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._workshop_rights import ensure
from backend.app.api.routes.label_devices import _job_out, _load_device, _require_subsystem
from backend.app.api.routes.labels import _render, _resolve_deeplink_base, _stream_pdf, _without_swatches
from backend.app.core.auth import (
    RequestCredentials,
    RequirePermission,
    acting_user,
    request_credentials,
    require_permission,
)
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.core.printer_scope import request_printer_scope
from backend.app.core.timezones import client_timezone
from backend.app.models.label_template import LabelSheet
from backend.app.models.user import User
from backend.app.schemas.label_device import LabelJobOut
from backend.app.schemas.order_label import (
    MAX_ORDER_LABELS,
    OrderLabelJobCreate,
    OrderLabelJobPreview,
    OrderLabelPictureRequest,
    OrderLabelRequest,
)
from backend.app.services import label_picture
from backend.app.services.label_dispatch import enqueue_jobs, render_job_png, render_options, resolve_template
from backend.app.services.label_gate import draw, sheet_of, warning_headers
from backend.app.services.label_template import LabelSheetSpec, LabelTemplateSpec, fits_within
from backend.app.services.order_labels import ArchiveReach, order_label_contexts, resolve_order_design
from backend.app.utils.http import build_content_disposition

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/order-labels", tags=["labels"])

_ARCHIVES_READ_ALL = require_permission(Permission.ARCHIVES_READ_ALL)
_ARCHIVES_READ_OWN = require_permission(Permission.ARCHIVES_READ_OWN)


async def _reach(request: Request, db: AsyncSession, user: User | None, creds: RequestCredentials) -> ArchiveReach:
    """The prints a label may be dated by: the caller's printers, and the archives they may read."""
    scope = request_printer_scope(request)
    printers = frozenset(scope) if scope is not None else None
    if await creds.allows(_ARCHIVES_READ_ALL):
        return ArchiveReach(printers=printers)
    if await creds.allows(_ARCHIVES_READ_OWN):
        actor = await acting_user(request, db, user)
        if actor is not None:
            return ArchiveReach(printers=printers, owner_id=actor.id)
    return ArchiveReach(sees_none=True)


async def _contexts(
    request: Request, db: AsyncSession, user: User | None, creds: RequestCredentials, orders
) -> list[dict[str, str]]:
    return await order_label_contexts(
        db,
        orders,
        reach=await _reach(request, db, user, creds),
        tz=client_timezone(request),
        deeplink_base=await _resolve_deeplink_base(request, db),
    )


async def _design(db: AsyncSession, body: OrderLabelRequest) -> tuple[LabelTemplateSpec, LabelSheetSpec | None]:
    """The order design, and the paper it is laid onto if any – checked as a spool label's are."""
    spec = await resolve_order_design(db, body.template_id)
    sheet: LabelSheetSpec | None = None
    if body.sheet_id is not None:
        sheet_row = await db.get(LabelSheet, body.sheet_id)
        if sheet_row is None:
            raise HTTPException(404, f"Label sheet {body.sheet_id} not found")
        sheet = sheet_of(sheet_row)
        if not fits_within(spec.width_mm, spec.height_mm, sheet.cell_width_mm, sheet.cell_height_mm):
            raise HTTPException(
                400,
                f"'{spec.name}' is {spec.width_mm:g} × {spec.height_mm:g} mm and does not fit "
                f"a {sheet.cell_width_mm:g} × {sheet.cell_height_mm:g} mm cell of '{sheet.name}'",
            )
    if body.starting_position != 1:
        if sheet is None:
            raise HTTPException(422, "A starting position applies only to a sheet of labels")
        if body.starting_position > sheet.per_page:
            raise HTTPException(422, f"The starting position must be between 1 and {sheet.per_page} on this sheet")
    return spec, sheet


@router.post("")
async def render_order_labels(
    body: OrderLabelRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.ORDERS_READ),
    creds: RequestCredentials = Depends(request_credentials),
) -> StreamingResponse:
    """Order labels as a PDF – one label a page, or laid onto a sheet from its first free cell."""
    if len(body.orders) * body.copies > MAX_ORDER_LABELS:
        raise HTTPException(
            422, f"At most {MAX_ORDER_LABELS} labels in one request – choose fewer orders or fewer copies"
        )
    spec, sheet = await _design(db, body)
    contexts = await _contexts(request, db, user, creds, body.orders)
    # A bag's copies side by side: the same label again, not the next order's.
    contexts = [context for context in contexts for _ in range(body.copies)]
    pdf, warnings = await draw(
        _render, spec, sheet, contexts, monochrome=body.monochrome, starting_position=body.starting_position
    )
    stem = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in (sheet.name if sheet else spec.name))
    return _stream_pdf(pdf, f"bamdude-order-labels-{stem.strip('-').lower()}.pdf", warnings)


@router.post("/png")
async def save_order_labels_as_pictures(
    body: OrderLabelPictureRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.ORDERS_READ),
    creds: RequestCredentials = Depends(request_credentials),
) -> StreamingResponse:
    """One PNG for one order, a ZIP for several – the label at its own size, never the page.

    ⚠️ One picture an order: copies and the starting cell are facts about paper, and a
    program that takes a picture prints it as often as it is told.
    """
    spec = await resolve_order_design(db, body.template_id)
    if body.monochrome:
        spec = _without_swatches(spec)
    label_picture.checked(spec, body.dpi, labels=len(body.orders))
    contexts = await _contexts(request, db, user, creds, body.orders)
    names = label_picture.picture_names(
        [
            (entry.project_id, context.get("order_name", ""))
            for entry, context in zip(body.orders, contexts, strict=True)
        ]
    )
    try:
        pictures, warnings = await label_picture.label_pictures(spec, contexts, dpi=body.dpi)
        if len(pictures) == 1:
            content, media_type = pictures[0], "image/png"
            disposition = build_content_disposition(
                names[0], ascii_fallback=f"order-label-{body.orders[0].project_id:04d}.png"
            )
        else:
            content, media_type = await draw(label_picture.bundle, names, pictures), "application/zip"
            disposition = build_content_disposition(f"bamdude-order-labels-{body.dpi}dpi.zip")
    except label_picture.BundleTooLarge:
        raise HTTPException(
            413,
            f"These labels come to more than {label_picture.MAX_BUNDLE_BYTES // (1024 * 1024)} MB as pictures – "
            "save fewer at a time or choose a lower resolution",
        ) from None
    headers = {"Content-Disposition": disposition, "Content-Length": str(len(content)), "Cache-Control": "no-store"}
    if warnings:
        headers.update(warning_headers(warnings))
    return StreamingResponse(io.BytesIO(content), media_type=media_type, headers=headers)


async def _ready_device(db: AsyncSession, device_id: int):
    await _require_subsystem(db)
    device = await _load_device(db, device_id)
    if not device.enabled:
        raise HTTPException(
            409,
            f"'{device.name or device.installation_id}' has not been adopted – enable it before printing to it",
        )
    return device


@router.post("/jobs", response_model=list[LabelJobOut], status_code=201)
async def queue_order_labels(
    body: OrderLabelJobCreate,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.ORDERS_READ),
    creds: RequestCredentials = Depends(request_credentials),
) -> list[LabelJobOut]:
    """Draw an order label for each order and queue it for a label printer.

    ⚠️ The job keeps its order's id without a foreign key, as a spool label keeps its
    spool's: the picture is drawn now, and deleting the order changes nothing queued.
    """
    await ensure(creds, Permission.LABEL_JOBS_CREATE)
    device = await _ready_device(db, body.device_id)
    spec = await resolve_template(db, device, body.template_id, subject="order")
    contexts = await _contexts(request, db, user, creds, body.orders)
    jobs, warnings = await enqueue_jobs(
        db,
        device=device,
        spec=spec,
        contexts=contexts,
        spool_ids=[None] * len(contexts),
        project_ids=[entry.project_id for entry in body.orders],
        template_id=body.template_id,
        copies=body.copies,
        user_id=user.id if user else None,
    )
    if warnings:
        response.headers.update(warning_headers(warnings))
    return [_job_out(job) for job in jobs]


@router.post("/jobs/preview")
async def preview_order_label_job(
    body: OrderLabelJobPreview,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.ORDERS_READ),
    creds: RequestCredentials = Depends(request_credentials),
) -> StreamingResponse:
    """The picture the label printer would get for one order, without queueing anything."""
    await ensure(creds, Permission.LABEL_JOBS_CREATE)
    await _require_subsystem(db)
    device = await _load_device(db, body.device_id)
    spec = await resolve_template(db, device, body.template_id, subject="order")
    contexts = await _contexts(request, db, user, creds, [body.order])
    png, warnings = await draw(render_job_png, spec, contexts[0], **render_options(spec, device))
    headers = {"Content-Length": str(len(png)), "Cache-Control": "no-store"}
    if warnings:
        headers.update(warning_headers(warnings))
    return StreamingResponse(io.BytesIO(png), media_type="image/png", headers=headers)
