"""What a person can do with a printer's plugs, decided in one place.

The web card and the Telegram bot ask the same questions — which plug is the printer's power,
which plugs the printer has, what each of them can be told to do — and answer them here, so a
second door cannot grow a second answer (spec telegram-printer-plugs-and-sensors).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.smart_plug import SmartPlug
from backend.app.schemas.smart_plug import plug_type_problems
from backend.app.services.mqtt_relay import mqtt_relay
from backend.app.services.printer_manager import printer_manager
from backend.app.services.smart_plug_manager import is_monitor_only, is_script_plug, plug_switched, smart_plug_manager

__all__ = [
    "PlugKind",
    "PlugReading",
    "PrinterPlugs",
    "SwitchOutcome",
    "can_be_switched",
    "is_script_plug",
    "main_plug_rank",
    "pick_main_plug",
    "plug_kind",
    "printer_plugs",
    "read_live",
    "reports_power",
    "switch_by_person",
]


def can_be_switched(plug: SmartPlug) -> bool:
    """Whether the control endpoint can actually turn this plug on and off.

    ⚠️ Two kinds cannot, and the card's on/off button is useless on both:

    - A Home Assistant **script**. It can be run, not switched.
    - An **MQTT** plug. We subscribe to it and never publish, so the control
      endpoint rejects it as monitor-only — and an MQTT plug is exactly the kind
      that reports watts, so without this ahead of the power tiebreak below it
      would take the row off a plug that can actually be switched.
    """
    return not is_script_plug(plug) and plug.plug_type != "mqtt"


def reports_power(plug: SmartPlug) -> bool:
    """Whether the plug is CONFIGURED with somewhere to read watts from.

    ⚠️ Read from the configuration rather than measured: this runs on every
    printer card render, and probing each plug would mean an HTTP round trip per
    plug. So it is approximate in both directions — an HA plug with no dedicated
    power sensor may still report watts from the switch entity's own attribute,
    and a Tasmota device without energy metering is counted here as if it had
    it. Only a live read could tell, and this only ever breaks a tie between
    plugs that are otherwise equally eligible, so neither miss decides anything
    on its own.
    """
    if plug.plug_type == "homeassistant":
        return bool(plug.ha_power_entity)
    if plug.plug_type == "mqtt":
        return bool(plug.mqtt_power_topic or plug.mqtt_topic)
    if plug.plug_type == "rest":
        return bool(plug.rest_power_path)
    return True  # Tasmota and zigbee, whose firmware reports power when the hardware has it


def main_plug_rank(plug: SmartPlug) -> tuple:
    """Sort key for choosing the printer's main power plug, best first.

    ⚠️ A printer's plugs are NOT interchangeable. The card's Power row carries
    the power on/off and auto-off-after-print controls, so it has to land on the
    plug that actually feeds the printer — pointing those at an enclosure fan is
    the same harm ``controls_printer_power`` was added to prevent for the
    scheduler's power-on. Ordered:

    1. It can be switched at all — the row's buttons are the point of it.
    2. ``controls_printer_power`` — the flag that says this plug feeds the
       printer, as opposed to an accessory that merely follows the print cycle.
    3. ``enabled`` — a disabled plug ignores automation, so its auto-off toggle
       would sit there doing nothing.
    4. ``show_on_printer_card`` — ⚠️ RANKED, not filtered: excluding hidden plugs
       outright would strip the Power row, and with it the on/off button, from a
       printer whose only plug has the flag off. It sorts below the power flag
       because a display preference must not hand power control to an accessory.
    5. Reports power, so the row shows watts rather than "--" where there is a
       choice.
    6. Lowest id, so the answer never depends on row order. The query had no
       ORDER BY at all, which on PostgreSQL means a plain UPDATE can move a row
       and silently swap which plug the card calls the printer's power.

    ⚠️ Deliberately NOT shared with the energy helper in ``main.py``. That one
    wants the plug that METERS the printer, and an MQTT monitor-only plug is an
    ideal answer there while being useless here — switchability leads this rank
    and would push exactly the best meter to the bottom. Two questions, two
    answers; merging them would silently spoil one.
    """
    return (
        not can_be_switched(plug),
        not plug.controls_printer_power,
        not plug.enabled,
        not plug.show_on_printer_card,
        not reports_power(plug),
        plug.id,
    )


def pick_main_plug(plugs: list[SmartPlug]) -> SmartPlug | None:
    """The plug the printer card shows as its power, or None if there are none."""
    return min(plugs, key=main_plug_rank, default=None)


PlugKind = Literal["switch", "script", "monitor", "incomplete"]


def plug_kind(plug) -> PlugKind:
    """What a person can do with this plug.

    - ``incomplete`` — its own type's rule refuses the row (``plug_type_problems``): no driver is
      asked anything until it is fixed in the web.
    - ``script`` — a Home Assistant script: it is run, never switched or read.
    - ``monitor`` — an MQTT meter without a command topic: it is read, there is nowhere to send
      a command.
    - ``switch`` — everything else: turned on and off.
    """
    if plug_type_problems(plug):
        return "incomplete"
    if is_script_plug(plug):
        return "script"
    if is_monitor_only(plug):
        return "monitor"
    return "switch"


@dataclass(frozen=True)
class PrinterPlugs:
    """A printer's plugs as a person sees them: its power plug, then the rest it shows."""

    main: SmartPlug | None
    others: list[SmartPlug] = field(default_factory=list)


async def printer_plugs(db: AsyncSession, printer_id: int) -> PrinterPlugs:
    """The printer's power plug (``pick_main_plug``), then its other plugs shown on the card, by id.

    ⚠️ The power plug is there even with ``show_on_printer_card`` off — that flag ranks it, it does
    not hide it (see ``main_plug_rank``); the others follow the flag, as on the web card.
    """
    rows = await db.execute(select(SmartPlug).where(SmartPlug.printer_id == printer_id).order_by(SmartPlug.id))
    plugs = list(rows.scalars().all())
    main = pick_main_plug(plugs)
    others = [plug for plug in plugs if plug is not main and plug.show_on_printer_card]
    return PrinterPlugs(main, others)


async def _driver(plug: SmartPlug, db: AsyncSession):
    """The plug's driver, from the single place a plug type becomes one (``get_service_for_plug``)."""
    return await smart_plug_manager.get_service_for_plug(plug, db)


SwitchOutcome = Literal["done", "incomplete", "unreachable"]


async def switch_by_person(db: AsyncSession, plug: SmartPlug, action: Literal["on", "off", "toggle"]) -> SwitchOutcome:
    """THE door a person switches a plug through — the web's control button and the Telegram bot.

    ⚠️ A door that calls a driver itself copies what has to follow a switch, and copies drift
    (``test_plug_switch_has_one_door.py``). After the driver accepts:

    - the stored state; an explicit ON clears ``auto_off_executed`` (a manual ON re-arms auto-off);
    - an explicit OFF of a plug that FEEDS its printer (``controls_printer_power``) marks the printer
      offline at once — an accessory switching off leaves the printer's state alone (#2629);
    - a toggle reads back the state the device ended in, for the stored state and the relay only;
    - ``plug_switched``: the relay announce, and after an explicit on / off the scripts linked to the
      printer (``"manual"``); a toggle runs none (``"none"``).

    ``incomplete`` — the row's own type's rule refuses it (``plug_type_problems``) and no driver is
    asked; ``unreachable`` — the driver did not accept, and nothing is written. Running a Home
    Assistant script is ``"on"``.
    """
    if plug_type_problems(plug):
        return "incomplete"

    # MQTT plugs have a command channel (mqtt_command_topic + payloads); one configured without it
    # is handled a layer down: the driver returns False and the switch reads as unreachable.
    service = await _driver(plug, db)
    if action == "on":
        success = await service.turn_on(plug)
        expected_state = "ON"
    elif action == "off":
        success = await service.turn_off(plug)
        expected_state = "OFF"
    else:
        success = await service.toggle(plug)
        expected_state = None  # the device says what a toggle left it in
    if not success:
        return "unreachable"

    toggled_state = None
    if action == "toggle":
        try:
            toggled_state = (await service.get_status(plug) or {}).get("state")
        except Exception:
            toggled_state = None
        if toggled_state not in ("ON", "OFF"):
            toggled_state = None
        else:
            plug.last_state = toggled_state

    if expected_state:
        plug.last_state = expected_state
        if expected_state == "ON":
            plug.auto_off_executed = False
        elif plug.printer_id and plug.controls_printer_power:
            printer_manager.mark_printer_offline(plug.printer_id)
    plug.last_checked = datetime.now(timezone.utc)
    await db.commit()

    switched_to = expected_state or toggled_state
    if switched_to:
        await plug_switched(plug, switched_to == "ON", scripts="manual" if expected_state else "none", db=db)
    return "done"


@dataclass(frozen=True)
class PlugReading:
    """What a plug says right now. ``energy`` holds the driver's figures as it gave them."""

    state: str | None
    reachable: bool
    device_name: str | None
    energy: dict | None

    @property
    def watts(self) -> float | None:
        """The draw now, or None when the plug gave no figure — never a made-up 0.

        A known OFF is 0 W whatever the figure says (``inv-plug-power-off-is-zero``): an open relay
        carries no load, and cheap plugs keep repeating their last reading after switching off.
        """
        power = (self.energy or {}).get("power")
        if power is None:
            return None
        return 0.0 if self.state == "OFF" else power


_UNREACHABLE = PlugReading(None, False, None, None)


async def read_live(db: AsyncSession, plug: SmartPlug, *, timeout: float | None = None) -> PlugReading:
    """Ask the plug what it is doing now, and store the state it reports.

    An incomplete row answers unreachable without asking a driver. An MQTT plug is read from its
    subscription, never asked. Every other type asks its driver; ``timeout`` bounds those device
    calls only, and a device that does not answer in time reads as unreachable with nothing
    written — a screen waiting on several plugs must not hang on one.
    """
    if plug_type_problems(plug):
        return _UNREACHABLE

    if plug.plug_type == "mqtt":
        data = mqtt_relay.smart_plug_service.get_plug_data(plug.id)
        if not data:
            return _UNREACHABLE
        reachable = mqtt_relay.smart_plug_service.is_reachable(plug.id)
        if reachable and data.state:
            plug.last_state = data.state
            plug.last_checked = datetime.now(timezone.utc)
            await db.commit()
        energy = None
        if data.power is not None or data.energy is not None:
            energy = {"power": data.power, "today": data.energy}
        return PlugReading(data.state, reachable, None, energy)

    service = await _driver(plug, db)

    async def ask() -> tuple[dict, dict | None]:
        status = await service.get_status(plug)
        energy = await service.get_energy(plug) if status["reachable"] else None
        return status, energy

    try:
        status, energy = await asyncio.wait_for(ask(), timeout) if timeout is not None else await ask()
    except TimeoutError:
        return _UNREACHABLE

    if status["reachable"]:
        plug.last_state = status["state"]
        plug.last_checked = datetime.now(timezone.utc)
        await db.commit()
    return PlugReading(status["state"], status["reachable"], status.get("device_name"), energy or None)
