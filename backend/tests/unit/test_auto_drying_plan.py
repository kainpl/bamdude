"""Auto-drying from the shared drying plan (upstream #3892).

A rack AMS dries only as far as its dryer reaches: its dryer's slots decide the
temperature, the time and the humidity threshold, and the dryer's humidity is
the one that triggers a cycle. A Studio-profiled spool takes Studio's settings
(capped mid-print by its printing, softening and heat distortion temperatures),
and an unattended cycle stays at the inlet-safe temperature. Spools assigned to
slots the printer reports blank, and bypass-fed ones, count as the popover
counts them.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services.drying_plan import DEFAULT_MATERIAL_TABLE, assigned_trays, plan_drying
from backend.app.services.print_scheduler import PrintScheduler
from backend.tests.unit.test_scheduler_auto_drying import _DryingTestBase

PLA = {"tray_type": "PLA", "tray_info_idx": "GFA00"}
PETG = {"tray_type": "PETG", "tray_info_idx": "GFG00"}
TPU = {"tray_type": "TPU", "tray_info_idx": "GFU06"}


def _ams3h(trays: dict[int, dict], *, dryer_humidity=70, humidity="70", dryer_slots=(5, 7)) -> dict:
    """The H3C's AMS 3H as raw_data holds it once ``direct_rack.lift_rack_drying`` ran."""
    unit = {
        "id": 32,
        "module_type": "n10a",
        "dry_time": 0,
        "humidity_raw": humidity,
        "dry_sf_reason": [],
        "tray": [{"id": str(slot), **trays.get(slot, {"tray_type": ""})} for slot in range(9)],
    }
    if dryer_slots is not None:
        unit["zone_info"] = [{"zone_id": 1, "zone_slots": list(dryer_slots)}]
        unit["dry_zone_id"] = 1
        unit["dry_zone_slots"] = list(dryer_slots)
        unit["dry_zone_humidity"] = dryer_humidity
    return unit


class TestAutoDryingARackAms(_DryingTestBase):
    @pytest.fixture
    def scheduler(self):
        scheduler = PrintScheduler()
        scheduler._is_printer_idle = MagicMock(return_value=True)
        return scheduler

    async def _pass(self, scheduler, mock_pm, unit, thresholds=None, vt_tray=None, model="H3C"):
        state = MagicMock()
        state.raw_data = {"ams": [unit], "vt_tray": vt_tray or []}
        state.firmware_version = "01.01.00.00"
        state.state = "IDLE"
        mock_pm.get_status.return_value = state
        mock_pm.is_connected.return_value = True
        mock_pm.get_model.return_value = model
        mock_pm.send_drying_command.return_value = True
        settings = {
            "queue_drying_enabled": self._make_setting("false"),
            "ambient_drying_enabled": self._make_setting("true"),
            "ams_humidity_fair": self._make_setting("60"),
            "queue_drying_block": self._make_setting("false"),
            "drying_presets": None,
            "ams_humidity_thresholds": self._make_setting(thresholds) if thresholds else None,
        }
        db = AsyncMock()
        db.execute = AsyncMock(side_effect=self._make_db_side_effect(settings))
        with patch("backend.app.services.print_scheduler.supports_drying", return_value=True):
            await scheduler._check_auto_drying(db, [], set())

    @pytest.mark.asyncio
    @patch("backend.app.services.print_scheduler.printer_manager")
    async def test_dries_the_dryer_slots_at_their_coolest_spool(self, mock_pm, scheduler):
        """PETG and PLA in the dryer, TPU (75 °C, 18 h) outside it: PLA's 55 °C for 12 h."""
        await self._pass(scheduler, mock_pm, _ams3h({0: TPU, 5: PETG, 7: PLA}))

        mock_pm.send_drying_command.assert_called_once_with(1, 32, 55, 12, mode=1, filament="PLA")
        assert 1 in scheduler._drying_in_progress

    @pytest.mark.asyncio
    @patch("backend.app.services.print_scheduler.printer_manager")
    async def test_the_dryers_humidity_triggers_it_not_the_units(self, mock_pm, scheduler):
        """The unit's own reading is the ambient zone's, which a cycle cannot lower."""
        await self._pass(scheduler, mock_pm, _ams3h({5: PETG, 7: PLA}, dryer_humidity=30, humidity="80"))
        mock_pm.send_drying_command.assert_not_called()

        await self._pass(scheduler, mock_pm, _ams3h({5: PETG, 7: PLA}, dryer_humidity=80, humidity="30"))
        mock_pm.send_drying_command.assert_called_once()

    @pytest.mark.asyncio
    @patch("backend.app.services.print_scheduler.printer_manager")
    async def test_the_humidity_threshold_reads_only_the_dryer_slots(self, mock_pm, scheduler):
        """TPU's strict threshold belongs to a slot the dryer does not reach."""
        thresholds = '{"TPU": 20, "default": 60}'
        await self._pass(scheduler, mock_pm, _ams3h({0: TPU, 5: PETG}, dryer_humidity=40), thresholds)
        mock_pm.send_drying_command.assert_not_called()

        await self._pass(scheduler, mock_pm, _ams3h({5: TPU}, dryer_humidity=40), thresholds)
        # TPU 75A: Studio recommends 75 °C in the AMS 3H; unattended, its filament end
        # stays in the inlet, so auto-drying holds it to its 70 °C heat distortion temp.
        mock_pm.send_drying_command.assert_called_once_with(1, 32, 70, 18, mode=1, filament="TPU")

    @pytest.mark.asyncio
    @patch("backend.app.services.print_scheduler.printer_manager")
    async def test_a_bypass_fed_spool_counts_as_the_slots(self, mock_pm, scheduler):
        """TPU fed through PrintTool 6's bypass inlet: slot 6 reports empty, input 250 has the TPU."""
        thresholds = '{"TPU": 20, "default": 60}'
        no_spool = {"tray_type": "", "state": 9, "exists": False}
        tpu_on_250 = {"id": "250", "tray_type": "TPU", "tray_info_idx": "GFU00"}

        await self._pass(scheduler, mock_pm, _ams3h({5: no_spool, 7: PETG}, dryer_humidity=40), thresholds)
        mock_pm.send_drying_command.assert_not_called()

        await self._pass(
            scheduler, mock_pm, _ams3h({5: no_spool, 7: PETG}, dryer_humidity=40), thresholds, [tpu_on_250]
        )
        # PETG's 65 °C, TPU's 18 h; TPU's 70 °C heat distortion temp does not bind below it.
        mock_pm.send_drying_command.assert_called_once_with(1, 32, 65, 18, mode=1, filament="PETG")

    @pytest.mark.asyncio
    @patch("backend.app.services.print_scheduler.printer_manager")
    async def test_no_dryer_reported_means_no_cycle(self, mock_pm, scheduler):
        await self._pass(scheduler, mock_pm, _ams3h({5: PETG, 7: PLA}, dryer_slots=None))
        mock_pm.send_drying_command.assert_not_called()

    @pytest.mark.asyncio
    @patch("backend.app.services.print_scheduler.printer_manager")
    async def test_the_ams_3p_dries_through_the_p3c_module(self, mock_pm, scheduler):
        """A deviation from upstream, which leaves the AMS 3P alone: BamDude drives the P3C "ht" module
        (``direct_rack.lift_rack_drying``), so its two slots dry by the plan, at its own Studio column."""
        unit = {
            "id": 33,
            "module_type": "n11a",
            "dry_time": 0,
            "humidity_raw": "30",
            "dry_sf_reason": [],
            "ht_dryer": True,
            "dry_zone_id": 0,
            "dry_zone_slots": [1, 3],
            "dry_zone_humidity": 70,
            "tray": [{"id": str(slot), "tray_type": ""} for slot in range(4)],
        }
        unit["tray"][1] = {"id": "1", **PETG}
        await self._pass(scheduler, mock_pm, unit, model="P3C")
        mock_pm.send_drying_command.assert_called_once_with(1, 33, 65, 12, mode=1, filament="PETG")

        mock_pm.reset_mock()
        await self._pass(scheduler, mock_pm, {**unit, "ht_dryer": False}, model="P3C")
        mock_pm.send_drying_command.assert_not_called()


class TestMidPrintStudioCap(_DryingTestBase):
    """A Studio-profiled spool mid-print takes Studio's cap, not the old preset-minus-5."""

    @pytest.mark.asyncio
    @patch("backend.app.services.print_scheduler.printer_manager")
    async def test_tpu_95a_on_an_ams_ht_mid_print(self, mock_pm):
        state = MagicMock()
        state.raw_data = {
            "ams": [
                {
                    "id": 128,
                    "module_type": "n3s",
                    "dry_time": 0,
                    "humidity_raw": "75",
                    "dry_sf_reason": [],
                    "tray": [{"id": "0", "tray_type": "TPU", "tray_info_idx": "GFU01"}],
                }
            ]
        }
        state.firmware_version = "01.03.00.00"
        state.state = "RUNNING"
        mock_pm.get_status.return_value = state
        mock_pm.is_connected.return_value = True
        mock_pm.get_model.return_value = "H2D"
        mock_pm.send_drying_command.return_value = True
        scheduler = PrintScheduler()
        scheduler._is_printer_idle = MagicMock(return_value=False)
        db = AsyncMock()
        settings = {
            "queue_drying_enabled": self._make_setting("true"),
            "ambient_drying_enabled": self._make_setting("false"),
            "print_drying_enabled": self._make_setting("true"),
            "ams_humidity_fair": self._make_setting("60"),
            "queue_drying_block": self._make_setting("false"),
            "drying_presets": None,
        }
        db.execute = AsyncMock(side_effect=self._make_db_side_effect(settings))

        await scheduler._check_auto_drying(db, [], {1})

        # min(printing 45, softening 50, heat distortion 45) for 18 h, where the
        # material table's TPU row gave max(40, 75 - 5) = 70.
        mock_pm.send_drying_command.assert_called_once_with(1, 128, 45, 18, mode=1, filament="TPU")


class TestUnattendedCyclesStayInletSafe(_DryingTestBase):
    """Auto-drying sends the inlet-safe temperature, not Studio's recommendation."""

    @pytest.mark.asyncio
    @patch("backend.app.services.print_scheduler.printer_manager")
    @patch("backend.app.services.print_scheduler.supports_drying", return_value=True)
    async def test_tpu_alone_in_an_ams_ht(self, mock_sd, mock_pm):
        state = MagicMock()
        state.raw_data = {
            "ams": [
                {
                    "id": 128,
                    "module_type": "n3s",
                    "dry_time": 0,
                    "humidity_raw": "75",
                    "dry_sf_reason": [],
                    "tray": [{"id": "0", "tray_type": "TPU", "tray_info_idx": "GFU01"}],
                }
            ]
        }
        state.firmware_version = "01.03.00.00"
        state.state = "IDLE"
        mock_pm.get_status.return_value = state
        mock_pm.is_connected.return_value = True
        mock_pm.get_model.return_value = "H2D"
        mock_pm.send_drying_command.return_value = True
        scheduler = PrintScheduler()
        scheduler._is_printer_idle = MagicMock(return_value=True)
        db = AsyncMock()
        settings = {
            "queue_drying_enabled": self._make_setting("false"),
            "ambient_drying_enabled": self._make_setting("true"),
            "ams_humidity_fair": self._make_setting("60"),
            "queue_drying_block": self._make_setting("false"),
            "drying_presets": None,
        }
        db.execute = AsyncMock(side_effect=self._make_db_side_effect(settings))

        await scheduler._check_auto_drying(db, [], set())

        # Studio recommends 75 °C; TPU 95A's heat distortion temp in an AMS HT is 45 °C.
        mock_pm.send_drying_command.assert_called_once_with(1, 128, 45, 18, mode=1, filament="TPU")


class TestSpoolsAssignedToBlankSlots:
    """A spool put in a slot without feeding its filament is dried by the plan the popover shows.

    The printer reports the slot blank; the built-in inventory's assignment
    stands in for it, through the same ``assigned_trays`` the drying-plan route
    reads.
    """

    @staticmethod
    async def _run(db_session, printer_factory, unit: dict, spool_fields: dict, tray_id: int):
        from backend.app.models.settings import Settings
        from backend.app.models.spool import Spool
        from backend.app.models.spool_assignment import SpoolAssignment

        printer = await printer_factory(model="H3C")
        spool = Spool(label_weight=1000, **spool_fields)
        db_session.add(spool)
        await db_session.flush()
        db_session.add(SpoolAssignment(spool_id=spool.id, printer_id=printer.id, ams_id=unit["id"], tray_id=tray_id))
        db_session.add_all(
            [
                Settings(key="ambient_drying_enabled", value="true"),
                Settings(key="ams_humidity_fair", value="60"),
                Settings(key="auto_drying_sustained_minutes", value="0"),
            ]
        )
        await db_session.commit()

        state = MagicMock()
        state.state = "IDLE"
        state.firmware_version = "01.00.00.00"
        state.raw_data = {"ams": [unit]}
        scheduler = PrintScheduler()
        scheduler._is_printer_idle = MagicMock(return_value=True)
        with (
            patch("backend.app.services.print_scheduler.printer_manager") as mock_pm,
            patch("backend.app.services.print_scheduler.supports_drying", return_value=True),
        ):
            mock_pm.get_status.return_value = state
            mock_pm.is_connected.return_value = True
            mock_pm.get_model.return_value = "H3C"
            mock_pm.send_drying_command.return_value = True
            await scheduler._check_auto_drying(db_session, [], set())

        plan = plan_drying(
            unit, DEFAULT_MATERIAL_TABLE, printing=False, assigned=await assigned_trays(db_session, printer.id, unit)
        )
        return printer, mock_pm.send_drying_command, plan

    @pytest.mark.asyncio
    async def test_an_unloaded_pla_lowers_the_ams_2_pro_cycle(self, db_session, printer_factory):
        unit = {
            "id": 0,
            "module_type": "n3f",
            "dry_time": 0,
            "humidity_raw": "75",
            "dry_sf_reason": [],
            "tray": [
                {"id": "0", "tray_type": "PETG", "tray_info_idx": "GFG00"},
                *({"id": str(slot), "tray_type": ""} for slot in (1, 2, 3)),
            ],
        }

        printer, send, plan = await self._run(
            db_session, printer_factory, unit, {"material": "PLA", "subtype": "Matte", "slicer_filament": "GFA01"}, 3
        )

        # PETG alone would dry at 65 °C; the PLA in slot 4 holds the cycle at its 45.
        send.assert_called_once_with(printer.id, 0, 45, 12, mode=1, filament="PLA")
        assert (plan.inlet_safe_temp, plan.hours, plan.filament, plan.limiting_slots) == (45, 12, "PLA", (3,))

    @pytest.mark.asyncio
    async def test_an_unloaded_tpu_in_an_ams_ht_needs_nothing_pulled_out(self, db_session, printer_factory):
        """Loaded, auto-drying would hold TPU at its 45 °C inlet-safe temperature; unloaded there is no end."""
        unit = {
            "id": 128,
            "module_type": "n3s",
            "dry_time": 0,
            "humidity_raw": "75",
            "dry_sf_reason": [],
            "tray": [{"id": "0", "tray_type": ""}],
        }

        printer, send, plan = await self._run(
            db_session, printer_factory, unit, {"material": "TPU", "slicer_filament": "GFU02"}, 0
        )

        send.assert_called_once_with(printer.id, 128, 75, 18, mode=1, filament="TPU")
        assert (plan.temp, plan.inlet_safe_temp, plan.pull_out_slots) == (75, 75, ())
