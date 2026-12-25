"""A Spoolman slot assigned while its printer was offline is configured once it is back (upstream #3771).

The assign route and ``link_spool`` write ``spoolman_slot_assignments.pending_config`` when
nothing reached the printer -- no client, or a printer not connected, which refuses every
publish (m303). The built-in inventory has replayed such an assignment since the
fingerprint replay; this is the Spoolman ledger's replay, from ``main._on_ams_change``
under the printer's assignment lock, on every AMS report while a row is pending.

A pending row is configured when its slot is loaded and is not the one a running print
feeds from, through the same body as the route (``apply_spoolman_spool_to_slot``). Before
anything goes out the spool is read and judged as every confirming reader judges a
binding (``spoolman_spool_identity.verdict``, m266):

- ``same`` sends; ``unknown`` (a row from before m266) adopts the spool, then sends;
- ``other`` / ``gone`` (Spoolman's own "no such spool" only) end the pending state and
  remove the binding as a refuted one -- this printer's rows only, the printer whose lock
  the pass holds; a binding that is a print's evidence stays (``evidence_held``);
- an archived spool, or a slot reading a valid tag that is not the spool's (another reel
  went in), ends the pending state and sends nothing;
- Spoolman not answering, or a publish the printer refused, leaves it pending.

The pending state is written only while the row still names that spool -- number and
stamp (``spoolman_slot_ledger.set_pending``): a row another writer has given another
spool meanwhile keeps its own.
"""

from __future__ import annotations

import logging

from sqlalchemy import select

from backend.app.services import spoolman_spool_identity
from backend.app.utils import tray_ids

logger = logging.getLogger(__name__)


def _live_tray(state, ams_data: list, ams_id: int, tray_id: int) -> dict | None:
    """The slot's live tray: an AMS tray from the report, the external from ``vt_tray``."""
    if ams_id == tray_ids.EXTERNAL_AMS_ID:
        external = tray_ids.external_tray_id(tray_id)
        for entry in (getattr(state, "raw_data", None) or {}).get("vt_tray", []) or []:
            try:
                if isinstance(entry, dict) and int(entry.get("id", 254)) == external:
                    return entry
            except (TypeError, ValueError):
                continue
        return None
    from backend.app.api.routes.inventory import _find_tray_in_ams_data  # noqa: PLC0415

    return _find_tray_in_ams_data(ams_data, ams_id, tray_id)


def reads_another_reel(tray: dict, spool: dict) -> bool:
    """Whether the slot reads a valid tag that is not one the spool is known by.

    The tray's uuid and chip uid (a Bambu chip's padding off) against the spool's native
    tags and ``extra.tag``. A slot with no valid tag says nothing about its reel.
    """
    from backend.app.services.spool_tag_matcher import is_valid_tag  # noqa: PLC0415
    from backend.app.services.spoolman import (  # noqa: PLC0415
        ams_chip_uid,
        is_linkable_tag_uid,
        normalize_tag_uid,
        spool_tag_uids,
    )

    tag_uid = tray.get("tag_uid") or ""
    tray_uuid = tray.get("tray_uuid") or ""
    if not is_valid_tag(tag_uid, tray_uuid):
        return False
    uid = normalize_tag_uid(tag_uid)
    live = {normalize_tag_uid(tray_uuid), uid, ams_chip_uid(uid, True)}
    live = {value for value in live if is_linkable_tag_uid(value)}
    known = {normalize_tag_uid(value) for value in spool_tag_uids(spool)}
    return not (live & known)


async def configured_client():
    """The Spoolman client of the configured address, or None when there is none."""
    from backend.app.api.routes.settings import get_setting  # noqa: PLC0415
    from backend.app.core.database import async_session  # noqa: PLC0415
    from backend.app.services.spoolman import get_spoolman_client, init_spoolman_client  # noqa: PLC0415

    client = await get_spoolman_client()
    if client is not None:
        return client
    async with async_session() as db:
        url = (await get_setting(db, "spoolman_url") or "").strip()
    return await init_spoolman_client(url) if url else None


async def replay(printer_id: int, ams_data: list, *, printing_now: bool) -> None:
    """Configure this printer's pending Spoolman slots that the report shows loaded.

    The caller holds the printer's assignment lock. Never raises.
    """
    from backend.app.core.database import async_session  # noqa: PLC0415
    from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment as Row  # noqa: PLC0415
    from backend.app.services import spoolman_source_changes  # noqa: PLC0415
    from backend.app.services.printer_manager import printer_manager  # noqa: PLC0415

    state = printer_manager.get_status(printer_id)
    if not getattr(state, "connected", False):
        return
    try:
        async with async_session() as db:
            rows = (
                await db.execute(
                    select(Row.ams_id, Row.tray_id, Row.spoolman_spool_id, Row.spool_registered).where(
                        Row.printer_id == printer_id, Row.pending_config.is_(True)
                    )
                )
            ).all()
            if not rows or not await spoolman_source_changes.mode_on(db):
                return
            await db.commit()  # no read transaction is carried into the network reads
            client = await configured_client()
            if client is None:
                return
            for ams_id, tray_id, number, stamp in rows:
                await _replay_slot(
                    db, client, state, ams_data, (printer_id, ams_id, tray_id), number, stamp, printing_now
                )
    except Exception:  # noqa: BLE001 — a replay that fails leaves the rows pending for the next report
        logger.exception("[SPOOLMAN] Pending slot configuration failed on printer %s", printer_id)


async def _replay_slot(db, client, state, ams_data, slot, number: int, stamp: str | None, printing_now: bool) -> None:
    from backend.app.api.routes.inventory import tray_holds_filament  # noqa: PLC0415
    from backend.app.api.routes.spoolman_inventory import (  # noqa: PLC0415
        _map_spoolman_spool,
        apply_spoolman_spool_to_slot,
    )
    from backend.app.main import _slot_feeds_print  # noqa: PLC0415
    from backend.app.services import spoolman_slot_ledger  # noqa: PLC0415
    from backend.app.services.spoolman import SpoolmanNotFoundError  # noqa: PLC0415

    printer_id, ams_id, tray_id = slot
    tray = _live_tray(state, ams_data, ams_id, tray_id)
    if tray is None or not tray_holds_filament(tray):
        return
    if printing_now and _slot_feeds_print(state, ams_id, tray_id, printer_id=printer_id):
        # As the built-in replay (upstream 1cc7f4f18): not into the slot a print feeds
        # from; the first report after the print sends it.
        return
    try:
        spool = await client.get_spool(number)
    except SpoolmanNotFoundError:
        spool = None
    except Exception as e:  # noqa: BLE001 — Spoolman not answering: the row stays pending
        logger.warning("[SPOOLMAN] Pending slot %s: spool %s could not be read: %s", slot, number, e)
        return

    judged = spoolman_spool_identity.verdict(stamp, spool)
    if judged in (spoolman_spool_identity.OTHER, spoolman_spool_identity.GONE):
        await spoolman_slot_ledger.set_pending(
            db, slot=slot, spoolman_spool_id=number, spool_registered=stamp, pending=False
        )
        await _refute_on_this_printer(db, printer_id, number, spoolman_spool_identity.stamp_of(spool))
        return
    if spool.get("archived") or reads_another_reel(tray, spool):
        logger.info(
            "[SPOOLMAN] Pending slot %s: not configured for spool %s (%s)",
            slot,
            number,
            "archived" if spool.get("archived") else "the slot reads another reel's tag",
        )
        await spoolman_slot_ledger.set_pending(
            db, slot=slot, spoolman_spool_id=number, spool_registered=stamp, pending=False
        )
        return
    proved = spoolman_spool_identity.stamp_of(spool)
    if judged == spoolman_spool_identity.UNKNOWN:
        # A row from before m266: trust on first read, as every confirming reader.
        await spoolman_spool_identity.adopt(db, number, proved)
        await db.commit()
    try:
        sent = await apply_spoolman_spool_to_slot(
            db,
            mapped=_map_spoolman_spool(spool),
            spoolman_spool_id=number,
            spool_registered=proved or stamp,
            printer_id=printer_id,
            ams_id=ams_id,
            tray_id=tray_id,
            source="replay",
        )
    except Exception:  # noqa: BLE001 — not tried again: it would raise on every report
        await db.rollback()
        logger.exception("[SPOOLMAN] Pending slot %s: configuring spool %s failed", slot, number)
        sent = True
    if sent:
        await spoolman_slot_ledger.set_pending(
            db, slot=slot, spoolman_spool_id=number, spool_registered=proved or stamp, pending=False
        )


async def _refute_on_this_printer(db, printer_id: int, number: int, current: str | None) -> None:
    """Remove this printer's refuted rows of ``number`` -- the lock the pass holds is its own.

    Another printer's rows of the number go through that printer's own confirming readers;
    this printer's stay while they are a print's evidence (``evidence_held``), as
    :func:`spoolman_spool_identity.refute` keeps them.
    """
    from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment as Row  # noqa: PLC0415
    from backend.app.services import spool_single_slot  # noqa: PLC0415

    try:
        keep = frozenset(
            (await db.execute(select(Row.printer_id).where(Row.spoolman_spool_id == number))).scalars().all()
        ) - {printer_id}
        if await spoolman_spool_identity.evidence_held(db, printer_id):
            keep |= {printer_id}
            logger.warning(
                "[SPOOLMAN] Spool %s: the binding of printer %s is refuted and kept until its print's accounting ends",
                number,
                printer_id,
            )
        removed = await spoolman_spool_identity.remove_refuted(db, number, current, keep_printers=keep)
        await db.commit()
    except Exception:  # noqa: BLE001 — the binding stays refuted for the next reader
        await db.rollback()
        logger.exception("[SPOOLMAN] Could not remove the refuted binding of spool %s", number)
        return
    spoolman_spool_identity.forget_overlay(removed)
    for _printer, ams_id, tray_id in removed:
        logger.warning(
            "[SPOOLMAN] Slot %s/%s/%s: binding to spool %s removed before its pending configuration — %s",
            printer_id,
            ams_id,
            tray_id,
            number,
            "the spool is gone from Spoolman" if current is None else f"the number names another spool ({current})",
        )
    await spool_single_slot.announce(removed)
