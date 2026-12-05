"""Which plugs a printer has, and what a person can do with each (spec telegram-printer-plugs-and-sensors).

The bot lists every plug of a printer, the power plug first, and offers each the action its kind
allows: a switch is turned on and off, a Home Assistant script is run, a meter without a command
topic is only read, and a row its own type's rule refuses is sent to the web to be fixed.
"""

from __future__ import annotations

import pytest

import backend.app.models.printer_location  # noqa: F401
from backend.app.models.smart_plug import SmartPlug
from backend.app.services.plug_control import PrinterPlugs, plug_kind, printer_plugs


def _plug(**fields) -> SmartPlug:
    values = {"id": 1, "name": "plug", "plug_type": "tasmota", "ip_address": "192.168.1.5", "enabled": True}
    values.update(fields)
    return SmartPlug(**values)


class TestPlugKind:
    def test_a_tasmota_plug_is_a_switch(self):
        assert plug_kind(_plug()) == "switch"

    def test_a_home_assistant_script_is_run(self):
        assert plug_kind(_plug(plug_type="homeassistant", ip_address=None, ha_entity_id="script.purge")) == "script"

    def test_a_home_assistant_switch_entity_is_a_switch(self):
        assert plug_kind(_plug(plug_type="homeassistant", ip_address=None, ha_entity_id="switch.fan")) == "switch"

    def test_an_mqtt_meter_without_a_command_topic_is_only_read(self):
        assert plug_kind(_plug(plug_type="mqtt", ip_address=None, mqtt_topic="meter/state")) == "monitor"

    def test_an_mqtt_plug_with_a_command_topic_is_a_switch(self):
        plug = _plug(plug_type="mqtt", ip_address=None, mqtt_topic="p/state", mqtt_command_topic="p/set")
        assert plug_kind(plug) == "switch"

    def test_a_row_its_type_refuses_is_incomplete(self):
        assert plug_kind(_plug(ip_address=None)) == "incomplete"


class TestPrinterPlugs:
    @pytest.mark.asyncio
    async def test_the_mains_first_then_the_shown_ones_by_id(self, db_session, printer_factory, smart_plug_factory):
        printer = await printer_factory()
        fan = await smart_plug_factory(
            id=1, name="Fan", printer_id=printer.id, controls_printer_power=False, show_on_printer_card=True
        )
        await smart_plug_factory(
            id=2, name="Lamp", printer_id=printer.id, controls_printer_power=False, show_on_printer_card=False
        )
        mains = await smart_plug_factory(
            id=3, name="Mains", printer_id=printer.id, controls_printer_power=True, show_on_printer_card=False
        )

        plugs = await printer_plugs(db_session, printer.id)

        assert plugs.main.id == mains.id
        assert [p.id for p in plugs.others] == [fan.id]

    @pytest.mark.asyncio
    async def test_a_printer_without_plugs(self, db_session, printer_factory):
        printer = await printer_factory()

        assert await printer_plugs(db_session, printer.id) == PrinterPlugs(None, [])

    @pytest.mark.asyncio
    async def test_another_printers_plugs_are_not_listed(self, db_session, printer_factory, smart_plug_factory):
        mine = await printer_factory()
        theirs = await printer_factory()
        await smart_plug_factory(name="Theirs", printer_id=theirs.id, show_on_printer_card=True)

        assert await printer_plugs(db_session, mine.id) == PrinterPlugs(None, [])
