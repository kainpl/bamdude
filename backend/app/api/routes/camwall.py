"""Read-only Cam Wall feed for token-authenticated kiosk displays (upstream #2531).

The Cam Wall inside the SPA runs on the ordinary printers API, behind a JWT. A
wall pinned to a TV has no login, so it authenticates with a long-lived
``camwall``-scoped token carried in the URL — and a URL on a lobby screen is
about as private as a sticky note.

That is why this endpoint exists instead of letting a token through to
``GET /printers``: the printer list carries ``serial_number`` and ``ip_address``
(see ``schemas/printer.py``), and neither belongs on a screen in a shared room.
What a wall tile actually draws is the whole payload here — a name, a connection
flag, a state, a progress bar.

Notably absent is the print filename. A token wall renders the compact status
overlay, so the part being printed is never named to the room; the field simply
isn't served rather than being served and then hidden client-side. That is also
the line between this scope and ``overlay``, which *does* name the file.
"""

import logging

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import RequireCamWallToken
from backend.app.core.database import get_db
from backend.app.core.printer_scope import request_printer_scope, where_strict as printer_scope_where_strict
from backend.app.models.camera import Camera
from backend.app.models.printer import Printer
from backend.app.services.printer_manager import printer_manager

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/camwall", tags=["camwall"])


def _kiosk_preheat(info: dict | None) -> dict | None:
    if not info:
        return None
    return {
        "stage": info.get("stage"),
        "soak_seconds": info.get("soak_seconds", 0),
        "soak_ends_at": info.get("soak_ends_at"),
    }


@router.get("/printers")
async def list_camwall_printers(
    request: Request = None,
    _: None = RequireCamWallToken,
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """Every available printer plus the handful of status fields a tile draws.

    One call for the whole wall rather than one per printer: a kiosk polls this
    on a fixed interval with no WebSocket to invalidate it, and N+1 requests
    every few seconds is a poor trade for a screen nobody is interacting with.

    Ordered by name so tile positions stay put across polls — a wall that
    reshuffles itself is unusable to watch.

    Archived printers are excluded (BamDude divergence — upstream has no such
    axis). Archiving is the soft-retire that hides a printer everywhere while
    keeping its history; a retired machine reappearing on a lobby wall would
    defeat the point. Maintenance mode (``is_active=False``) is deliberately NOT
    filtered: that printer is still on the farm and its tile should stay visible.

    Only the printers the token's owner reaches (N62, ``require_camwall_token``).
    """
    query = select(Printer).where(Printer.archived.is_(False))
    if (in_scope := printer_scope_where_strict(request_printer_scope(request), Printer.id)) is not None:
        query = query.where(in_scope)
    result = await db.execute(query.order_by(Printer.name))
    printers = list(result.scalars().all())

    payload: list[dict] = []
    for printer in printers:
        state = printer_manager.get_status(printer.id)
        entry: dict = {
            "id": printer.id,
            "name": printer.name,
            "camera_rotation": printer.camera_rotation or 0,
            # Mirrors get_printer_status(): no state object at all means the
            # printer was never connected this run; a state object still has to
            # be asked whether its link is currently up.
            "connected": bool(state and state.connected),
            "state": None,
            "progress": None,
            "remaining_time": None,
            "layer_num": None,
            "total_layers": None,
            "total_layers_source": "unknown",
            # Codes only — enough for the client to run the same
            # filterKnownHMSErrors() it uses on the authenticated wall, so the
            # error chip means the same thing in both modes.
            "hms_errors": [],
            # A queue job heating the printer before its start (upstream #3839): the stage and its soak only.
            "queue_preheat": _kiosk_preheat(printer_manager.get_queue_preheat(printer.id)),
        }
        if state is not None:
            from backend.app.services.layer_projection import resolve_layer_pair

            layers = resolve_layer_pair(printer_manager, printer.id, state)
            entry.update(
                {
                    "state": state.state,
                    "progress": state.progress,
                    "remaining_time": state.remaining_time,
                    "layer_num": layers.layer_num,
                    "total_layers": layers.total_layers,
                    "total_layers_source": layers.source,
                    "hms_errors": [
                        {
                            "code": e.code,
                            "attr": e.attr,
                            "module": e.module,
                            "severity": e.severity,
                            "actions": e.actions or [],
                        }
                        for e in (state.hms_errors or [])
                    ],
                }
            )
        payload.append(entry)

    return payload


@router.get("/cameras")
async def list_camwall_cameras(
    _: None = RequireCamWallToken,
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """The standalone cameras a kiosk wall draws beside the printers.

    ⚠️ **No URL, ever.** The same rule that keeps ``serial_number`` out of the
    printer feed above: this list is fetched with a token that travels in a URL
    on a lobby screen, and an RTSP camera's credentials live inside its own URL.
    A tile needs a name, a rotation and a place — the frames come through
    ``/cameras/{id}/stream``, which the stream token gates separately.

    Switched-off cameras are excluded rather than sent with a flag: a kiosk has
    nobody to explain a greyed-out tile to.
    """
    rows = (await db.execute(select(Camera).where(Camera.enabled.is_(True)).order_by(Camera.name))).scalars().all()
    return [
        {
            "id": camera.id,
            "name": camera.name,
            "rotation": camera.rotation or 0,
            "location_id": camera.location_id,
        }
        for camera in rows
    ]
