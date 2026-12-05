"""A printer's plugs and sensors in the bot (spec telegram-printer-plugs-and-sensors).

The «🔌 Plugs & sensors» screen lists every plug of the printer — its power plug first — with its
live state and the button its kind allows (``plug_control.plug_kind``): a switch is turned on and
off, a Home Assistant script is run, a meter is only read, an incomplete row is sent to the web.
Below, the printer's sensors, read-only. Every tap re-asks the chat's right and printer scope and
that the plug still belongs to this printer, and switches only through
``plug_control.switch_by_person`` — the door the web's control button uses too.

Callbacks: ``power:show:{printer}``, ``power:on|off_ask|off|run:{printer}:{plug}``. The prefix
collides with no catch-all, so the router's place among the others does not matter.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from backend.app.core import database
from backend.app.i18n import escape_md, get_language, t
from backend.app.models.smart_plug import SmartPlug
from backend.app.services.plug_control import (
    PlugReading,
    PrinterPlugs,
    plug_kind,
    printer_plugs,
    read_live,
    switch_by_person,
)
from backend.app.services.plug_power_summary import PowerSummary, power_summary
from backend.app.services.printer_sensors import SensorLine, printer_sensor_lines
from backend.app.services.telegram_handlers.common import NS, deny_out_of_scope, get_printers_data, has_perm

if TYPE_CHECKING:
    from backend.app.models.telegram_chat import TelegramChat

router = Router()
logger = logging.getLogger(__name__)

READ_PLUGS = "smart_plugs:read"
CONTROL_PLUGS = "smart_plugs:control"
READ_SENSORS = "smart_sensors:read"

# How long the screen waits for one device. A device that does not answer reads as unreachable —
# the screen of several plugs must not hang on one (HA, Tasmota and REST are asked over HTTP).
LIVE_READ_SECONDS = 5.0
LABEL_NAME_MAX = 24
# Telegram refuses a callback answer longer than this — and a refused question is an Off that
# cannot be asked at all.
ALERT_MAX = 200
PRINTING = ("RUNNING", "PAUSE")
_SENSOR_ICONS = {"temperature": "\U0001f321", "humidity": "\U0001f4a7"}
_SENSOR_ICON = "\U0001f4df"
_NO_READING = PlugReading(None, False, None, None)


def _number(value: float) -> str:
    """Tenths at most, a trailing ``.0`` dropped — the web's ``formatReading``."""
    text = f"{round(float(value), 1):.1f}"
    return text[:-2] if text.endswith(".0") else text


def _cut(name: str) -> str:
    return name if len(name) <= LABEL_NAME_MAX else name[:LABEL_NAME_MAX] + "…"


def _alert(lang: str, key: str, name: str) -> str:
    """A callback answer naming ``name``, the name cut so the whole text fits Telegram's limit."""
    text = t(lang, NS, key, name=name)
    excess = len(text) - ALERT_MAX
    if excess <= 0:
        return text
    return t(lang, NS, key, name=name[: max(len(name) - excess - 1, 1)] + "…")


def _watts(reading: PlugReading) -> float | None:
    """The draw as a number, or None — a figure that is not one (a multi-channel list) is not shown."""
    watts = reading.watts
    if isinstance(watts, bool) or not isinstance(watts, int | float):
        return None
    return float(watts)


async def _read(plug_id: int) -> PlugReading:
    """One plug's live state on a session of its own — the screen reads its plugs side by side.

    A device that fails reads as unreachable, as one that does not answer does: one plug must not
    take the screen of the others with it.
    """
    try:
        async with database.async_session() as db:
            plug = await db.get(SmartPlug, plug_id)
            if plug is None:
                return _NO_READING
            return await read_live(db, plug, timeout=LIVE_READ_SECONDS)
    except Exception:  # noqa: BLE001 — the screen of several plugs outlives one failing device
        logger.warning("Telegram plugs screen: reading plug %s failed", plug_id, exc_info=True)
        return _NO_READING


async def _no_read() -> PlugReading:
    return _NO_READING


def _plug_line(lang: str, name: str, kind: str, is_main: bool, reading: PlugReading) -> str:
    if kind == "script":
        return f"▶ {escape_md(name)}"
    icon = "⚡" if is_main else "\U0001f50c"
    if kind == "incomplete":
        return f"{icon} {escape_md(name)} · {escape_md(t(lang, NS, 'power.needs_setup'))}"
    if not reading.reachable:
        return f"{icon} {escape_md(name)} · {escape_md(t(lang, NS, 'power.unreachable'))}"
    parts = []
    if reading.state in ("ON", "OFF"):
        parts.append(reading.state)
    watts = _watts(reading)
    if watts is not None:
        parts.append(f"{_number(watts)} {t(lang, NS, 'power.unit_w')}")
    return f"{icon} {escape_md(name)} · {escape_md(' · '.join(parts) or '—')}"


def _sensor_line(lang: str, line: SensorLine) -> str:
    if line.value is not None:
        shown = f"{_number(line.value)} {line.unit}" if line.unit else _number(line.value)
    else:
        shown = line.text or "—"
    text = f"{_SENSOR_ICONS.get(line.kind, _SENSOR_ICON)} {line.name}: {shown}"
    if line.alarm:
        text += " ⚠️"
    if line.stale:
        text += f" ({t(lang, NS, 'power.stale')})"
    return escape_md(text)


def _plug_buttons(lang: str, printer_id: int, plug_id: int, name: str, kind: str, reading: PlugReading) -> list:
    label = _cut(name)

    def button(key: str, verb: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(
            text=f"{t(lang, NS, key)} · {label}", callback_data=f"power:{verb}:{printer_id}:{plug_id}"
        )

    if kind == "script":
        return [button("power.btn_run", "run")]
    if kind != "switch":
        return []
    state = reading.state if reading.reachable else None
    if state == "ON":
        return [button("power.btn_off", "off_ask")]
    if state == "OFF":
        return [button("power.btn_on", "on")]
    # Unknown (no state topic, no answer): both, never a blind toggle.
    return [button("power.btn_on", "on"), button("power.btn_off", "off_ask")]


async def render_power_screen(
    printer: dict, tg_chat: TelegramChat | None, lang: str
) -> tuple[str, InlineKeyboardMarkup]:
    """The screen of one printer: its plugs (live), then its sensors, and the buttons the chat may use."""
    printer_id = printer["id"]
    can_read = has_perm(tg_chat, READ_PLUGS)
    can_control = can_read and has_perm(tg_chat, CONTROL_PLUGS)
    can_sensors = has_perm(tg_chat, READ_SENSORS)

    async with database.async_session() as db:
        plugs = await printer_plugs(db, printer_id) if can_read else PrinterPlugs(None, [])
        listed = [plug for plug in (plugs.main, *plugs.others) if plug is not None]
        # Plain values: the rows are read after this session is gone.
        rows = [(plug.id, plug.name, plug_kind(plug), plug is plugs.main) for plug in listed]
        sensors = await printer_sensor_lines(db, printer_id) if can_sensors else []

    readings = await asyncio.gather(
        *(_read(plug_id) if kind in ("switch", "monitor") else _no_read() for plug_id, _n, kind, _m in rows)
    )

    lines = [f"\U0001f50c *{escape_md(printer['name'])}* — {escape_md(t(lang, NS, 'power.title'))}"]
    buttons: list[list[InlineKeyboardButton]] = []
    for (plug_id, name, kind, is_main), reading in zip(rows, readings, strict=True):
        lines.append(_plug_line(lang, name, kind, is_main, reading))
        if can_control:
            row = _plug_buttons(lang, printer_id, plug_id, name, kind, reading)
            if row:
                buttons.append(row)
    if sensors:
        lines.append("")
        lines.extend(_sensor_line(lang, line) for line in sensors)
    if not rows and not sensors:
        lines.append(escape_md(t(lang, NS, "power.empty")))

    buttons.append(
        [
            InlineKeyboardButton(
                text=f"\U0001f504 {t(lang, NS, 'printers.btn_refresh')}", callback_data=f"power:show:{printer_id}"
            ),
            InlineKeyboardButton(text=f"◀️ {t(lang, NS, 'printers.btn_back')}", callback_data=f"printer:{printer_id}"),
        ]
    )
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


def _summary_text(lang: str, summary: PowerSummary) -> str:
    if not summary.fresh:
        return "—"
    parts = [summary.state] if summary.state in ("ON", "OFF") else []
    if summary.watts is not None:
        parts.append(f"{_number(summary.watts)} {t(lang, NS, 'power.unit_w')}")
    return " · ".join(parts) or "—"


async def card_power_parts(
    printer: dict, tg_chat: TelegramChat | None, lang: str
) -> tuple[str | None, list[list[InlineKeyboardButton]], list[InlineKeyboardButton]]:
    """What the printer card shows of its power: (the line, rows first on the card, the screen's row).

    The line is the power plug's last COLLECTED reading (``power_summary``) — the card asks no
    device, so it opens as fast as before. «⚡ Turn power on» is offered on an offline printer
    whose power plug is a switch not known to be ON; its tap ends on the screen, whose live read
    shows the new state — the card would still show the reading taken before the switch.
    """
    can_read = has_perm(tg_chat, READ_PLUGS)
    can_control = can_read and has_perm(tg_chat, CONTROL_PLUGS)
    can_sensors = has_perm(tg_chat, READ_SENSORS)
    if not (can_read or can_sensors):
        return None, [], []
    printer_id = printer["id"]

    async with database.async_session() as db:
        plugs = await printer_plugs(db, printer_id) if can_read else PrinterPlugs(None, [])
        main = plugs.main
        main_id, main_kind = (main.id, plug_kind(main)) if main is not None else (None, None)
        summary = await power_summary(db, main) if main is not None else None
        has_plug = main is not None or bool(plugs.others)
        sensors = await printer_sensor_lines(db, printer_id) if can_sensors else []

    line = None
    # A script has no power to show; its button is on the screen.
    if summary is not None and main_kind != "script":
        line = f"\U0001f50c {escape_md(t(lang, NS, 'power.power_line'))}: {escape_md(_summary_text(lang, summary))}"

    first: list[list[InlineKeyboardButton]] = []
    known_on = summary is not None and summary.fresh and summary.state == "ON"
    if not printer.get("connected") and can_control and main_kind == "switch" and not known_on:
        first.append(
            [
                InlineKeyboardButton(
                    text=f"⚡ {t(lang, NS, 'power.btn_power_on')}", callback_data=f"power:on:{printer_id}:{main_id}"
                )
            ]
        )

    screen: list[InlineKeyboardButton] = []
    if has_plug or sensors:
        label = f"\U0001f50c {t(lang, NS, 'power.btn_screen')}"
        if any(sensor.alarm for sensor in sensors):
            label += " ⚠️"
        screen.append(InlineKeyboardButton(text=label, callback_data=f"power:show:{printer_id}"))
    return line, first, screen


async def _printer(tg_chat: TelegramChat | None, printer_id: int) -> dict | None:
    return next((p for p in await get_printers_data(tg_chat) if p["id"] == printer_id), None)


async def _edit(callback: CallbackQuery, text: str, markup: InlineKeyboardMarkup) -> None:
    try:
        await callback.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as exc:
        # «Refresh» on a screen nothing changed on: Telegram refuses an identical edit.
        if "message is not modified" not in str(exc):
            raise


async def _redraw(callback: CallbackQuery, tg_chat: TelegramChat | None, printer_id: int, lang: str) -> None:
    printer = await _printer(tg_chat, printer_id)
    if printer is None:
        return
    text, markup = await render_power_screen(printer, tg_chat, lang)
    await _edit(callback, text, markup)


async def show_power_screen(callback: CallbackQuery, printer_id: int, tg_chat: TelegramChat | None) -> None:
    """Answer the tap and draw the screen — for ``power:show`` and the card's buttons."""
    lang = await get_language()
    printer = await _printer(tg_chat, printer_id)
    if printer is None:
        await callback.answer(t(lang, NS, "printers.not_found"), show_alert=True)
        return
    await callback.answer()
    text, markup = await render_power_screen(printer, tg_chat, lang)
    await _edit(callback, text, markup)


@router.callback_query(F.data.startswith("power:show:"))
async def cb_power_show(callback: CallbackQuery, tg_chat: TelegramChat | None = None) -> None:
    lang = await get_language()
    if not (has_perm(tg_chat, READ_PLUGS) or has_perm(tg_chat, READ_SENSORS)):
        await callback.answer(t(lang, NS, "auth.no_permission"), show_alert=True)
        return
    printer_id = int(callback.data.split(":")[2])
    if await deny_out_of_scope(callback, tg_chat, printer_id):
        return
    await show_power_screen(callback, printer_id, tg_chat)


async def _plug_for_tap(callback: CallbackQuery, tg_chat, db, lang: str, kinds: set[str]):
    """The tap's plug after every check, or None with the refusal already answered.

    Checked now, not when the keyboard was drawn: the right, the chat's printer scope, that the
    plug still exists and belongs to this printer, and that its kind takes this action.
    """
    _prefix, _verb, printer_id, plug_id = callback.data.split(":")
    printer_id, plug_id = int(printer_id), int(plug_id)
    # Both rights, as the buttons were drawn: the tap ends on the screen, which shows plugs only
    # to a chat that may read them.
    if not (has_perm(tg_chat, READ_PLUGS) and has_perm(tg_chat, CONTROL_PLUGS)):
        await callback.answer(t(lang, NS, "auth.no_permission"), show_alert=True)
        return None, printer_id
    if await deny_out_of_scope(callback, tg_chat, printer_id):
        return None, printer_id
    # An archived or deactivated printer has left the bot: an old keyboard does not reach it.
    if await _printer(tg_chat, printer_id) is None:
        await callback.answer(t(lang, NS, "printers.not_found"), show_alert=True)
        return None, printer_id
    plug = await db.get(SmartPlug, plug_id)
    if plug is None or plug.printer_id != printer_id:
        await callback.answer(t(lang, NS, "power.changed"), show_alert=True)
        return False, printer_id
    kind = plug_kind(plug)
    if kind not in kinds:
        key = "power.needs_setup" if kind == "incomplete" else "power.changed"
        await callback.answer(t(lang, NS, key), show_alert=True)
        return False, printer_id
    return plug, printer_id


_DONE = {"on": "power.done_on", "off": "power.done_off", "run": "power.done_run"}


async def _answer_late(callback: CallbackQuery, text: str, show_alert: bool = False) -> None:
    """Answer after the switch. Linked scripts can keep it past Telegram's answer window; the switch
    has happened by then, so a refused answer must not cost the redraw."""
    try:
        await (callback.answer(text, show_alert=True) if show_alert else callback.answer(text))
    except TelegramBadRequest as exc:
        if "query is too old" not in str(exc) and "query ID is invalid" not in str(exc):
            raise
        logger.info("Telegram plug: the answer came after Telegram's window (%s)", exc)


async def _act(callback: CallbackQuery, tg_chat: TelegramChat | None, verb: str) -> None:
    lang = await get_language()
    kinds = {"script"} if verb == "run" else {"switch"}
    async with database.async_session() as db:
        plug, printer_id = await _plug_for_tap(callback, tg_chat, db, lang, kinds)
        if plug is None:
            return
        if plug is not False:
            plug_id = plug.id
            outcome = await switch_by_person(db, plug, "off" if verb == "off" else "on")
            logger.info(
                "Telegram plug %s: bot=%s chat=%s printer=%s plug=%s -> %s",
                verb,
                getattr(tg_chat, "provider_id", None),
                getattr(tg_chat, "chat_id", None),
                printer_id,
                plug_id,
                outcome,
            )
            if outcome == "done":
                await _answer_late(callback, t(lang, NS, _DONE[verb]))
            elif outcome == "incomplete":
                await _answer_late(callback, t(lang, NS, "power.needs_setup"), show_alert=True)
            else:
                await _answer_late(callback, t(lang, NS, "power.unreachable"), show_alert=True)
    await _redraw(callback, tg_chat, printer_id, lang)


@router.callback_query(F.data.startswith("power:on:"))
async def cb_power_on(callback: CallbackQuery, tg_chat: TelegramChat | None = None) -> None:
    """Turn on — no question: turning a printer on is the point of the button."""
    await _act(callback, tg_chat, "on")


@router.callback_query(F.data.startswith("power:off:"))
async def cb_power_off(callback: CallbackQuery, tg_chat: TelegramChat | None = None) -> None:
    """Turn off — reached only from the question ``power:off_ask`` drew."""
    await _act(callback, tg_chat, "off")


@router.callback_query(F.data.startswith("power:run:"))
async def cb_power_run(callback: CallbackQuery, tg_chat: TelegramChat | None = None) -> None:
    """Run a Home Assistant script: ``on``, as the web runs it."""
    await _act(callback, tg_chat, "run")


@router.callback_query(F.data.startswith("power:off_ask:"))
async def cb_power_off_ask(callback: CallbackQuery, tg_chat: TelegramChat | None = None) -> None:
    """Ask before turning off: only the keyboard changes, as the Stop question does.

    When the plug feeds the printer (its power plug, or ``controls_printer_power``) and the printer
    is printing, the question is the web's warning, as an alert.
    """
    lang = await get_language()
    async with database.async_session() as db:
        plug, printer_id = await _plug_for_tap(callback, tg_chat, db, lang, {"switch"})
        if not plug:
            if plug is False:
                await _redraw(callback, tg_chat, printer_id, lang)
            return
        main = (await printer_plugs(db, printer_id)).main
        feeds = plug.controls_printer_power or (main is not None and main.id == plug.id)
        plug_id, plug_name = plug.id, plug.name

    printer = await _printer(tg_chat, printer_id)
    printing = bool(printer and printer.get("connected") and printer.get("state") in PRINTING)
    if feeds and printing:
        await callback.answer(_alert(lang, "power.off_warning_printing", printer["name"]), show_alert=True)
    else:
        await callback.answer(_alert(lang, "power.off_confirm", plug_name), show_alert=False)
    await callback.message.edit_reply_markup(
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=f"✅ {t(lang, NS, 'power.btn_confirm_off', name=_cut(plug_name))}",
                        callback_data=f"power:off:{printer_id}:{plug_id}",
                    ),
                    InlineKeyboardButton(
                        text=f"✖ {t(lang, NS, 'power.btn_cancel')}", callback_data=f"power:show:{printer_id}"
                    ),
                ]
            ]
        )
    )
