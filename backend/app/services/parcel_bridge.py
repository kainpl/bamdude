"""Use only adopted, opt-in desktop queues. Never retry a label on an uncertain driver result."""

from io import BytesIO
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.models.label_device import LabelDevice, LabelJob
from backend.app.services import label_dispatch, label_gate, label_picture, parcel_profiles


class Submit(parcel_profiles.PrintRequest):
    operation: UUID


def pictures(docs, dpi):
    result = []
    for doc in docs:
        picture = label_picture.parcel_image(doc, dpi)
        png = BytesIO()
        picture.save(png, format="PNG")
        result.append(png.getvalue())
    return result


async def status(db, user, operation):
    rows = (
        await db.execute(
            select(LabelJob.id, LabelJob.status)
            .where(LabelJob.parcel_token.startswith(str(operation) + ":"), LabelJob.created_by == user.id)
            .order_by(LabelJob.id)
        )
    ).all()
    return [{"id": i, "state": "submitted" if state == "printed" else state} for i, state in rows]


def check(device, rule):
    if (
        not device
        or not device.enabled
        or device.driver != "windows-queue"
        or device.protocol_version != 2
        or device.transport != "windows"
        or device.cassette_barcode != rule.sheet
        or not device.installation_id.startswith("win:")
    ):
        raise HTTPException(409, "Select an adopted Windows queue with matching paper.")
    if not device.printer_reachable or device.paper_state == 0:
        raise HTTPException(409, "The desktop printer is unavailable.")


async def submit(db, user, issue_id, body):
    from backend.app.api.routes.settings import get_setting

    if (await get_setting(db, "device_labels_enabled") or "").lower() != "true":
        raise HTTPException(409, "Device labels are disabled.")
    existing = await status(db, user, body.operation)
    if existing:
        return existing
    device = await db.scalar(select(LabelDevice).where(LabelDevice.installation_id == body.rule.destination))
    check(device, body.rule)
    docs = await parcel_profiles.batch(db, user, issue_id, body)
    if len(docs) * body.rule.copies > 50:
        raise HTTPException(422, "Send up to 50 labels at once.")
    dpi = round(label_dispatch.device_dots_per_mm(device) * 25.4)
    images = await label_gate.draw(pictures, docs, dpi)
    check(await db.get(LabelDevice, device.id, with_for_update=True, populate_existing=True), body.rule)
    for index, png in enumerate(images):
        db.add(
            LabelJob(
                device_id=device.id,
                created_by=user.id,
                parcel_token=f"{body.operation}:{index}",
                width_mm=100,
                height_mm=100,
                copies=body.rule.copies,
                image_png=png,
                status="queued",
            )
        )
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Check the previous print operation.") from None
    return await status(db, user, body.operation)
