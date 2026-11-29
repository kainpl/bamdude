"""A direct-connected nozzle rack's (H3C, P3C) slot predicate and its calibration refusals.

Since N01 stage C nothing a rack slot takes is refused here any more: load,
unload, RFID, drying, the K-profile and the calibration are sent in Bambu
Studio's own form by their writers (``bambu_mqtt``, ``utils/direct_rack``),
and whether a tray takes a slot command now is decided in one place
(``services/direct_rack_actions``). What stays:

* ``is_rack_slot`` — whether ``(ams_id, tray_id)`` is a rack AMS's slot or a
  direct rack's external input: the "use the rack wire" test;
* ``DirectRackRefused`` / ``refusal_for`` — a calibration start refused for a
  rack reason (the hotend the tray leads to does not match), worded from the
  routing catalogue.
"""

from __future__ import annotations

from fastapi import HTTPException

from backend.app.utils.tray_ids import EXTERNAL_AMS_ID, TrayLayout, as_layout, is_zmulti


class DirectRackRefused(Exception):
    """A direct rack's own reason (a routing code: ``rack_hotend_mismatch`` ...) refusing a calibration start.

    The route answers ``refusal_for(code)``: 409 with the code and its sentence.
    """

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def refusal_for(code: str) -> HTTPException:
    """The 409 for a direct rack's routing reason, worded from the routing catalogue."""
    from backend.app.services.filament_intake import routing_detail

    return HTTPException(409, {"error": code, "message": routing_detail(code)["message"]})


def is_rack_slot(layout: TrayLayout, ams_id: int, tray_id: int | None = None) -> bool:
    """Whether ``(ams_id, tray_id)`` is a rack AMS's slot or a direct rack's external input."""
    layout = as_layout(layout)
    if is_zmulti(layout.ams_type(ams_id)):
        return True
    return ams_id == EXTERNAL_AMS_ID and layout.direct_rack
