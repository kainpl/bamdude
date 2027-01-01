"""Per-dispatch originals and printable copies. Never put the carrier URL in a browser or a log."""

import asyncio
import http.client
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.models.stock_issue import NpBooking, ParcelDocument
from backend.app.services import label_gate, nova_poshta as np, np_booking

KIND = "nova_poshta"
LIMIT = 12 << 20


def fetch(secret, ref):
    # This legacy endpoint authenticates in the URL. No redirects, ambient proxy, debug logging or retries.
    key = np._key(secret)
    if not key or not key.isascii() or not key.isalnum():
        raise np.Unavailable
    conn = http.client.HTTPSConnection("my.novaposhta.ua", timeout=12)
    try:
        conn.set_debuglevel(0)
        conn.request("GET", f"/orders/printMarking100x100/orders[]/{UUID(ref)}/type/pdf/apiKey/{key}")
        response = conn.getresponse()
        if (
            response.status == 200
            and response.getheader("Content-Type", "").split(";")[0].strip().lower() == "application/pdf"
        ):
            data = response.read(LIMIT + 1)
            if len(data) <= LIMIT and data.startswith(b"%PDF-"):
                return data
    except (OSError, http.client.HTTPException, ValueError):
        pass
    finally:
        conn.close()
    raise np.Unavailable


def split(data: bytes, places: int) -> list[bytes]:
    if not 1 <= places <= 50 or len(data) > LIMIT:
        raise np.Unavailable
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "original.pdf").write_bytes(data)
        try:
            subprocess.run(
                [sys.executable, "-I", str(Path(__file__).resolve().with_name("np_marking_child.py")), str(places)],
                cwd=root,
                env={k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH", "LANG") if k in os.environ},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=18,
                check=True,
            )
            files = [root / f"{i + 1}.pdf" for i in range(places)]
            if (
                any(p.is_symlink() or not p.is_file() or p.stat().st_size > 4 << 20 for p in files)
                or sum(p.stat().st_size for p in files) > 24 << 20
            ):
                raise np.Unavailable
            pages = [p.read_bytes() for p in files]
            if len(set(pages)) == places and all(p.startswith(b"%PDF-") for p in pages):
                return pages
        except (OSError, subprocess.SubprocessError):
            pass
    raise np.Unavailable


async def confirmed(db, user, issue_id, lock=False):
    if lock:
        note, row = await np_booking.locked(db, issue_id)
    else:
        from backend.app.models.stock_issue import StockIssue

        note, row = await db.get(StockIssue, issue_id), await db.get(NpBooking, issue_id)
    if (
        not row
        or not note
        or row.owner != user.account_identity
        or not row.waybill
        or row.waybill != note.waybill
        or not row.carrier_ref
    ):
        raise HTTPException(404, "Confirmed booking required.")
    return row


def current(row):
    return select(ParcelDocument).where(
        ParcelDocument.issue_id == row.issue_id,
        ParcelDocument.kind == KIND,
        ParcelDocument.waybill == row.waybill,
        ParcelDocument.invalidated_at.is_(None),
    )


async def saved(db, row):
    items = (await db.scalars(current(row).order_by(ParcelDocument.place))).all()
    if items and [i.place for i in items] != list(range(row.places + 1)):
        raise np_booking.conflict()
    return [{"id": i.id, "place": i.place, "version": i.version} for i in items]


async def obtain(db, user, issue_id, operation):
    row = await confirmed(db, user, issue_id)
    if row.operation != str(operation):
        raise np_booking.conflict()
    docs = await saved(db, row)
    if docs:
        return docs
    if row.places > 50:
        raise HTTPException(422, "At most 50 marking pages at a time.")
    snapshot = (row.operation, row.carrier_ref, row.waybill, row.places)
    try:
        original = await asyncio.to_thread(fetch, await np_booking.key_for(db, row.owner), row.carrier_ref)
        pages = await label_gate.draw(split, original, row.places)
    except np.Unavailable:
        raise HTTPException(502, "The marking set could not be verified. No pages saved.") from None
    row = await confirmed(db, user, issue_id, True)
    if snapshot != (row.operation, row.carrier_ref, row.waybill, row.places):
        raise np_booking.conflict()
    docs = await saved(db, row)
    if docs:
        return docs
    for place, content in enumerate([original, *pages]):
        db.add(
            ParcelDocument(issue_id=issue_id, kind=KIND, place=place, version=1, waybill=row.waybill, content=content)
        )
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise np_booking.conflict() from None
    return await saved(db, row)
