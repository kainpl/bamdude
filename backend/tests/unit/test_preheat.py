"""Unit tests for the preheat / heat-soak stage (upstream Bambuddy #1468).

The stage is a standalone coroutine in ``services/preheat.py`` (BamDude runs it
from ``background_dispatch``, not upstream's ``PrintScheduler`` method). These
tests patch the settings readers + ``printer_manager`` + ``asyncio.sleep`` so the
wait/soak loops don't actually block, and assert on which client commands fired.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services import preheat
from backend.app.services.preheat import (
    _derive_chamber_target,
    _normalize_filament_type,
    preheat_and_soak,
)


def _make_client():
    client = MagicMock()
    client.set_bed_temperature = MagicMock(return_value=True)
    client.set_chamber_temperature = MagicMock(return_value=True)
    client.set_airduct_mode = MagicMock(return_value=True)
    return client


def _make_db():
    """DB stand-in whose ``commit()`` is awaitable — ``preheat_and_soak`` now
    commits to release the pooled connection before the heat-soak wait (#2572)."""
    db = MagicMock()
    db.commit = AsyncMock()
    return db


def _make_state(bed=100.0, chamber=60.0, airduct_mode=0, ams=None):
    return SimpleNamespace(
        temperatures={"bed": bed, "chamber": chamber},
        airduct_mode=airduct_mode,
        raw_data={"ams": ams if ams is not None else []},
    )


def _make_printer(model, pid=7):
    return SimpleNamespace(id=pid, model=model)


def _make_archive(bed_temperature=100):
    return SimpleNamespace(bed_temperature=bed_temperature)


def _feed(*ams_types, external=()):
    """The printer's feed snapshot: AMS unit 0 holding ``ams_types`` (source ids 0..3)
    and external feeds given as ``(id, type)`` pairs (254 deputy, 255 main)."""
    from backend.app.services.printer_feed_snapshot import FeedSource, PrinterFeedSnapshot

    sources = [FeedSource(id=i, kind="ams", material=t) for i, t in enumerate(ams_types) if t]
    sources += [FeedSource(id=tid, kind="external", material=t) for tid, t in external]
    return PrinterFeedSnapshot(7, "H2D", True, 1, "rev", True, True, True, tuple(sources))


def _derive(feed, targets, ams_mapping=None):
    with patch.object(preheat.printer_manager, "get_feed_snapshot", return_value=feed):
        return _derive_chamber_target(_make_printer("H2D"), targets, ams_mapping)


# --- pure helpers -----------------------------------------------------------


def test_normalize_filament_type():
    assert _normalize_filament_type("PLA Basic") == "PLA"
    assert _normalize_filament_type("PA-CF") == "PA-CF"
    assert _normalize_filament_type("abs") == "ABS"
    assert _normalize_filament_type("") == ""


def test_derive_chamber_target_max_across_slots():
    targets = {"PLA": 0, "PA": 50, "DEFAULT": 0}
    assert _derive(_feed("PLA Basic", "PETG"), targets) == 0  # PLA→0, PETG not mapped → DEFAULT 0
    assert _derive(_feed("PLA", "PA"), targets) == 50  # PA's 50 is binding over PLA's 0


# --- the trays THIS print loads (upstream #2886) -----------------------------
#
# The target was the maximum across every loaded tray, so one ASA spool parked
# in the AMS put a 45 °C chamber — and on a machine that cannot reach it, the
# whole max-wait plus soak — in front of every PLA job sharing the unit.

_TARGETS = {"PLA": 0, "PETG": 0, "ASA": 45, "DEFAULT": 0}


def test_a_print_that_loads_only_pla_does_not_heat_for_the_asa_beside_it():
    assert _derive(_feed("PETG", "PLA", "ASA", "PETG"), _TARGETS, [-1, 1]) == 0


def test_a_print_that_loads_the_asa_still_heats_for_it():
    assert _derive(_feed("PETG", "PLA", "ASA", "PETG"), _TARGETS, [1, 2]) == 45


def test_an_external_spool_the_print_loads_counts():
    """The scan used to look at the AMS alone, so an ASA print fed from outside derived 0."""
    assert _derive(_feed("PLA", external=[(255, "ASA")]), _TARGETS, [255]) == 45


@pytest.mark.parametrize("mapping", [None, [], [-1, -1], "not json"])
def test_a_print_without_a_usable_mapping_still_reads_the_whole_ams(mapping):
    """Narrowing to nothing would skip preheat for prints that need it — the
    silent failure. The external feed stays out of the unnarrowed scan, as before."""
    assert _derive(_feed("PLA", "ASA", external=[(255, "PLA")]), _TARGETS, mapping) == 45
    assert _derive(_feed("PLA", external=[(255, "ASA")]), _TARGETS, mapping) == 0


def test_the_mapping_can_arrive_as_stored_json():
    assert _derive(_feed("PLA", "ASA"), _TARGETS, "[0, -1]") == 0


@pytest.mark.parametrize(
    ("tray_type", "chamber"),
    [
        ("ASA-GF", 45),  # no row of its own → ASA's, not the 0 of an unknown type
        ("ABS-GF", 45),
        ("ASA-AERO", 45),
        ("PA-CF", 55),  # its own row still wins over PA's 50
        ("PETG-CF", 40),  # …and over PETG's 0
        ("PLA-AERO", 0),
        ("PPS-CF", 0),  # a base with no row falls to DEFAULT as before
    ],
)
def test_a_filled_or_foamed_type_takes_its_base_materials_chamber(tray_type, chamber):
    """Upstream #2902: the slot says ``ASA-GF`` since the type keeps its own name,
    and the bundled map lists base materials. The full type is tried first."""
    targets = {k.upper(): v for k, v in preheat.DEFAULT_PREHEAT_FILAMENT_TARGETS.items()}
    assert _derive(_feed(tray_type), targets) == chamber


def test_derive_chamber_target_no_ams_is_zero():
    assert _derive(_feed(), {"PLA": 0, "DEFAULT": 0}) == 0


@pytest.mark.asyncio
async def test_preheat_reads_the_mapping_the_job_carries():
    """The stage gets the job's options — the routing plan put the mapping there."""
    client = _make_client()
    with (
        patch.object(preheat, "_get_bool_setting", AsyncMock(return_value=True)),
        patch.object(
            preheat, "_get_int_setting", AsyncMock(side_effect=lambda _d, _k, default: 0 if "soak" in _k else 1)
        ),
        patch.object(preheat, "_get_preheat_filament_targets", AsyncMock(return_value=_TARGETS)),
        patch.object(preheat.printer_manager, "get_client", return_value=client),
        # The same two trays in the raw telemetry the old whole-unit scan read.
        patch.object(
            preheat.printer_manager,
            "get_status",
            return_value=_make_state(
                chamber=20, ams=[{"id": 0, "tray": [{"id": 0, "tray_type": "PLA"}, {"id": 1, "tray_type": "ASA"}]}]
            ),
        ),
        patch.object(preheat.printer_manager, "get_feed_snapshot", return_value=_feed("PLA", "ASA")),
        patch.object(preheat.asyncio, "sleep", AsyncMock()),
    ):
        await preheat_and_soak(
            _make_db(), _make_printer("H2D"), _make_archive(bed_temperature=60), options={"ams_mapping": [0]}
        )
    client.set_chamber_temperature.assert_not_called()


@pytest.mark.asyncio
async def test_get_preheat_filament_targets_defaults_and_parse():
    db = MagicMock()
    with patch.object(preheat, "_get_setting_str", AsyncMock(return_value=None)):
        defaults = await preheat._get_preheat_filament_targets(db)
    assert defaults["PA"] == 50 and defaults["PLA"] == 0 and defaults["DEFAULT"] == 0
    with patch.object(preheat, "_get_setting_str", AsyncMock(return_value='{"abs": 55}')):
        parsed = await preheat._get_preheat_filament_targets(db)
    assert parsed["ABS"] == 55 and parsed["DEFAULT"] == 0  # DEFAULT always injected
    with patch.object(preheat, "_get_setting_str", AsyncMock(return_value="not json")):
        fallback = await preheat._get_preheat_filament_targets(db)
    assert fallback["PA"] == 50  # malformed → bundled defaults


# --- nothing to preheat FOR (upstream #3041, audit D8) -----------------------
#
# A 0 derived from the filament map used to skip only the chamber phase: the bed
# was heated, waited for and held for the full soak — five to seven minutes on
# every PLA print, buying nothing, since the print's own G-code heats the bed the
# moment it starts. Every older test ran with soak 0, so the default never showed.


async def _run(options, *, model="H2D", airduct_mode=0, feed=None, enabled=True, chamber=20):
    """The wait loop runs on a real-time deadline (900 s), so a stage that DOES run
    must find its targets already reached — pass ``chamber`` at or above the target."""
    client = _make_client()
    sleep = AsyncMock()
    with (
        patch.object(preheat, "_get_bool_setting", AsyncMock(return_value=enabled)),
        # The PRODUCTION defaults: 900 s max wait, 300 s soak.
        patch.object(preheat, "_get_int_setting", AsyncMock(side_effect=lambda _d, _k, default: default)),
        patch.object(preheat, "_get_preheat_filament_targets", AsyncMock(return_value=_TARGETS)),
        patch.object(preheat.printer_manager, "get_client", return_value=client),
        patch.object(
            preheat.printer_manager,
            "get_status",
            return_value=_make_state(bed=60, chamber=chamber, airduct_mode=airduct_mode),
        ),
        patch.object(preheat.printer_manager, "get_feed_snapshot", return_value=feed or _feed("PLA", "ASA")),
        patch.object(preheat.asyncio, "sleep", sleep),
    ):
        await preheat_and_soak(_make_db(), _make_printer(model), _make_archive(bed_temperature=60), options=options)
    return client, sleep


@pytest.mark.asyncio
async def test_a_print_whose_filaments_want_no_chamber_skips_the_whole_stage():
    client, sleep = await _run({"ams_mapping": [0]})  # PLA only

    client.set_bed_temperature.assert_not_called()
    sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_skip_still_puts_the_airduct_flap_back_to_cooling():
    """An H2D left sealed in heating mode by the ABS job before would cook the PLA."""
    client, _sleep = await _run({"ams_mapping": [0]}, airduct_mode=1)

    client.set_airduct_mode.assert_called_once_with("cooling")
    client.set_bed_temperature.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("model", "airduct_mode"), [("H2D", 0), ("P1S", 1)])
async def test_the_skip_sends_nothing_when_the_flap_is_already_right_or_absent(model, airduct_mode):
    client, _sleep = await _run({"ams_mapping": [0]}, model=model, airduct_mode=airduct_mode)

    client.set_airduct_mode.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options",
    [
        {"ams_mapping": [0], "preheat_chamber_target_override": 0},  # a typed 0: "bed only, please"
        {"ams_mapping": [0], "preheat_override": "on"},  # forced on for this print
    ],
)
async def test_an_explicit_request_still_heats_the_bed(options):
    client, _sleep = await _run(options)

    assert client.set_bed_temperature.call_args_list[0].args == (60,)  # initial set; refreshes follow


@pytest.mark.asyncio
async def test_a_print_that_wants_the_chamber_still_runs_the_stage():
    client, _sleep = await _run({"ams_mapping": [1]}, chamber=50)  # the ASA

    assert client.set_bed_temperature.call_args_list[0].args == (60,)
    assert client.set_chamber_temperature.call_args_list[0].args == (45,)


@pytest.mark.asyncio
async def test_setpoints_are_re_sent_every_minute_through_the_soak():
    # X2D firmware drops a setpoint ~300 s after it is set; the 300 s soak alone outlasts that.
    client, _sleep = await _run({"ams_mapping": [1]}, chamber=50)  # ASA: set once, then 300 s soak

    # Initial set + 5 refreshes; the fifth is a dip, so one exact send closes the stage.
    assert client.set_bed_temperature.call_count == 1 + 5 + 1
    assert client.set_chamber_temperature.call_count == 1 + 5 + 1


@pytest.mark.asyncio
async def test_refreshes_alternate_the_setpoint_because_a_repeat_does_not_restart_the_firmware_timer():
    # Same value re-sent leaves the X2D's 300 s expiry running; a changed value restarts it.
    client, _sleep = await _run({"ams_mapping": [1]}, chamber=50)  # ASA: chamber target 45

    # ...and the stage never hands the print the dipped value: it ends on the exact target.
    assert [c.args[0] for c in client.set_chamber_temperature.call_args_list] == [45, 44, 45, 44, 45, 44, 45]
    assert [c.args[0] for c in client.set_bed_temperature.call_args_list] == [60, 59, 60, 59, 60, 59, 60]


async def _run_soak(*, soak, get_client):
    """An ASA print whose targets are already reached, with a chosen soak and client lookup."""
    with (
        patch.object(preheat, "_get_bool_setting", AsyncMock(return_value=True)),
        patch.object(
            preheat,
            "_get_int_setting",
            AsyncMock(side_effect=lambda _d, key, default: soak if key == "preheat_soak_seconds" else default),
        ),
        patch.object(preheat, "_get_preheat_filament_targets", AsyncMock(return_value=_TARGETS)),
        patch.object(preheat.printer_manager, "get_client", side_effect=get_client),
        patch.object(preheat.printer_manager, "get_status", return_value=_make_state(bed=60, chamber=50)),
        patch.object(preheat.printer_manager, "get_feed_snapshot", return_value=_feed("PLA", "ASA")),
        patch.object(preheat.asyncio, "sleep", AsyncMock()),
    ):
        await preheat_and_soak(
            _make_db(), _make_printer("H2D"), _make_archive(bed_temperature=60), options={"ams_mapping": [1]}
        )


@pytest.mark.asyncio
async def test_an_even_number_of_refreshes_ends_on_the_target_without_an_extra_send():
    client = _make_client()
    await _run_soak(soak=240, get_client=lambda _pid: client)  # 4 refreshes: dip, target, dip, target

    assert [c.args[0] for c in client.set_chamber_temperature.call_args_list] == [45, 44, 45, 44, 45]
    assert [c.args[0] for c in client.set_bed_temperature.call_args_list] == [60, 59, 60, 59, 60]


@pytest.mark.asyncio
async def test_refreshes_reach_the_client_that_replaced_a_reconnected_one():
    # A reconnect replaces the manager's client; the retired one only answers "not connected".
    first, second = _make_client(), _make_client()
    current = [first]

    def get_client(_pid):
        if first.set_bed_temperature.call_count >= 3:  # initial set + two refreshes, then reconnect
            current[0] = second
        return current[0]

    await _run_soak(soak=300, get_client=get_client)

    assert [c.args[0] for c in first.set_bed_temperature.call_args_list] == [60, 59, 60]
    assert [c.args[0] for c in second.set_bed_temperature.call_args_list] == [59, 60, 59, 60]
    assert [c.args[0] for c in second.set_chamber_temperature.call_args_list] == [44, 45, 44, 45]


# --- preheat_and_soak: override resolution ----------------------------------


@pytest.mark.asyncio
async def test_override_off_skips_entirely():
    client = _make_client()
    with patch.object(preheat.printer_manager, "get_client", return_value=client):
        await preheat_and_soak(MagicMock(), _make_printer("H2D"), _make_archive(), options={"preheat_override": "off"})
    client.set_bed_temperature.assert_not_called()


@pytest.mark.asyncio
async def test_inherit_global_off_skips():
    client = _make_client()
    with (
        patch.object(preheat, "_get_bool_setting", AsyncMock(return_value=False)),
        patch.object(preheat.printer_manager, "get_client", return_value=client),
    ):
        await preheat_and_soak(
            MagicMock(), _make_printer("H2D"), _make_archive(), options={"preheat_override": "inherit"}
        )
    client.set_bed_temperature.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("observer_fails", [False, True])
async def test_on_runs_despite_global_off(observer_fails):
    client = _make_client()
    observer = AsyncMock(side_effect=RuntimeError("UI observer unavailable") if observer_fails else None)
    with (
        patch.object(preheat, "_get_bool_setting", AsyncMock(return_value=False)),
        patch.object(
            preheat, "_get_int_setting", AsyncMock(side_effect=lambda _d, _k, default: 0 if "soak" in _k else 1)
        ),
        patch.object(preheat, "_get_preheat_filament_targets", AsyncMock(return_value={"PLA": 0, "DEFAULT": 0})),
        patch.object(preheat.printer_manager, "get_client", return_value=client),
        patch.object(preheat.printer_manager, "get_status", return_value=_make_state()),
        patch.object(preheat.asyncio, "sleep", AsyncMock()),
    ):
        await preheat_and_soak(
            _make_db(),
            _make_printer("H2D"),
            _make_archive(bed_temperature=100),
            options={"preheat_override": "on"},
            on_heating=observer,
        )
    client.set_bed_temperature.assert_called_once_with(100)
    observer.assert_awaited_once()


# --- preheat_and_soak: chamber target + tiers -------------------------------


@pytest.mark.asyncio
async def test_explicit_chamber_override_beats_filament_map():
    client = _make_client()
    with (
        patch.object(preheat, "_get_bool_setting", AsyncMock(return_value=True)),
        patch.object(
            preheat, "_get_int_setting", AsyncMock(side_effect=lambda _d, _k, default: 0 if "soak" in _k else 1)
        ),
        patch.object(preheat.printer_manager, "get_client", return_value=client),
        patch.object(preheat.printer_manager, "get_status", return_value=_make_state(chamber=60)),
        patch.object(preheat.asyncio, "sleep", AsyncMock()),
    ):
        # H2D is a chamber-heater model → explicit target 55 fires M141 at 55.
        await preheat_and_soak(
            _make_db(),
            _make_printer("H2D"),
            _make_archive(),
            options={"preheat_override": "on", "preheat_chamber_target_override": 55},
        )
    client.set_chamber_temperature.assert_called_once_with(55)


@pytest.mark.asyncio
async def test_sensor_only_model_no_m141():
    """X1C reports chamber temp but has no active heater → M141 must NOT fire."""
    client = _make_client()
    with (
        patch.object(preheat, "_get_bool_setting", AsyncMock(return_value=True)),
        patch.object(
            preheat, "_get_int_setting", AsyncMock(side_effect=lambda _d, _k, default: 0 if "soak" in _k else 1)
        ),
        patch.object(preheat.printer_manager, "get_client", return_value=client),
        patch.object(preheat.printer_manager, "get_status", return_value=_make_state(chamber=60)),
        patch.object(preheat.asyncio, "sleep", AsyncMock()),
    ):
        await preheat_and_soak(
            _make_db(),
            _make_printer("X1C"),
            _make_archive(),
            options={"preheat_override": "on", "preheat_chamber_target_override": 50},
        )
    client.set_bed_temperature.assert_called_once()
    client.set_chamber_temperature.assert_not_called()  # sensor-only: no heater


@pytest.mark.asyncio
async def test_airduct_flip_to_heating_on_airduct_model():
    client = _make_client()
    with (
        patch.object(preheat, "_get_bool_setting", AsyncMock(return_value=True)),
        patch.object(
            preheat, "_get_int_setting", AsyncMock(side_effect=lambda _d, _k, default: 0 if "soak" in _k else 1)
        ),
        patch.object(preheat.printer_manager, "get_client", return_value=client),
        # current airduct = cooling (0); target > 0 wants heating (1) → flip fires.
        patch.object(preheat.printer_manager, "get_status", return_value=_make_state(chamber=60, airduct_mode=0)),
        patch.object(preheat.asyncio, "sleep", AsyncMock()),
    ):
        await preheat_and_soak(
            _make_db(),
            _make_printer("H2D"),
            _make_archive(),
            options={"preheat_override": "on", "preheat_chamber_target_override": 50},
        )
    client.set_airduct_mode.assert_called_once_with("heating")


@pytest.mark.asyncio
async def test_airduct_not_flipped_when_already_correct():
    client = _make_client()
    with (
        patch.object(preheat, "_get_bool_setting", AsyncMock(return_value=True)),
        patch.object(
            preheat, "_get_int_setting", AsyncMock(side_effect=lambda _d, _k, default: 0 if "soak" in _k else 1)
        ),
        patch.object(preheat.printer_manager, "get_client", return_value=client),
        # already heating (1) + target > 0 → no flip (idempotent).
        patch.object(preheat.printer_manager, "get_status", return_value=_make_state(chamber=60, airduct_mode=1)),
        patch.object(preheat.asyncio, "sleep", AsyncMock()),
    ):
        await preheat_and_soak(
            _make_db(),
            _make_printer("H2D"),
            _make_archive(),
            options={"preheat_override": "on", "preheat_chamber_target_override": 50},
        )
    client.set_airduct_mode.assert_not_called()


# --- preheat_and_soak: best-effort guards -----------------------------------


@pytest.mark.asyncio
async def test_missing_bed_temp_skips():
    client = _make_client()
    with (
        patch.object(preheat, "_get_bool_setting", AsyncMock(return_value=True)),
        patch.object(preheat, "_get_int_setting", AsyncMock(side_effect=lambda _d, _k, default: 1)),
        patch.object(preheat, "_get_preheat_filament_targets", AsyncMock(return_value={"PLA": 0, "DEFAULT": 0})),
        patch.object(preheat.printer_manager, "get_client", return_value=client),
    ):
        await preheat_and_soak(
            MagicMock(), _make_printer("H2D"), _make_archive(bed_temperature=None), options={"preheat_override": "on"}
        )
    client.set_bed_temperature.assert_not_called()  # no bed metadata → skip


@pytest.mark.asyncio
async def test_cancel_check_propagates():
    """A cancel raised in the wait loop aborts the stage (not swallowed)."""
    client = _make_client()

    class _Cancel(Exception):
        pass

    def _cancel():
        raise _Cancel()

    with (
        patch.object(preheat, "_get_bool_setting", AsyncMock(return_value=True)),
        patch.object(
            preheat, "_get_int_setting", AsyncMock(side_effect=lambda _d, _k, default: 0 if "soak" in _k else 60)
        ),
        patch.object(preheat, "_get_preheat_filament_targets", AsyncMock(return_value={"PLA": 0, "DEFAULT": 0})),
        patch.object(preheat.printer_manager, "get_client", return_value=client),
        # chamber below target so the loop would keep waiting → cancel_check fires first.
        patch.object(preheat.printer_manager, "get_status", return_value=_make_state(bed=20, chamber=20)),
        patch.object(preheat.asyncio, "sleep", AsyncMock()),
        pytest.raises(_Cancel),
    ):
        await preheat_and_soak(
            _make_db(),
            _make_printer("H2D"),
            _make_archive(),
            options={"preheat_override": "on", "preheat_chamber_target_override": 50},
            cancel_check=_cancel,
        )


# --- The printer refuses the chamber (errno -2) -----------------------------
# X2D, 2026-12-07: PETG left in an AMS slot. The printer answered set_ctt with
# errno -2 and never heated; the stage waited out max_wait and started the ABS
# print into a cold chamber. A refusal must fail the dispatch, loudly.


async def _run_refusal(*, stale=False, refuse_on_call=1):
    """Run an ASA print whose chamber never reaches target. The ``refuse_on_call``-th
    set_ctt reply records errno -2, the way ``_handle_set_ctt_reply`` does."""
    state = _make_state(bed=60, chamber=20)
    if stale:
        state.temperatures["_chamber_set_errno"] = -2
    client = _make_client()
    calls = []

    def _set_ctt(target):
        calls.append(target)
        if len(calls) == refuse_on_call:
            state.temperatures["_chamber_set_errno"] = -2
        return True

    client.set_chamber_temperature = MagicMock(side_effect=_set_ctt)
    clock = iter(range(0, 100000, 3))  # wait loop sees time advance 3 s per poll
    loop = MagicMock()
    loop.time = lambda: next(clock)
    with (
        patch.object(preheat, "_get_bool_setting", AsyncMock(return_value=True)),
        patch.object(preheat, "_get_int_setting", AsyncMock(side_effect=lambda _d, _k, default: default)),
        patch.object(preheat, "_get_preheat_filament_targets", AsyncMock(return_value=_TARGETS)),
        patch.object(preheat.printer_manager, "get_client", return_value=client),
        patch.object(preheat.printer_manager, "get_status", return_value=state),
        patch.object(preheat.printer_manager, "get_feed_snapshot", return_value=_feed("PLA", "ASA")),
        patch.object(preheat.asyncio, "sleep", AsyncMock()),
        patch.object(preheat.asyncio, "get_event_loop", return_value=loop),
    ):
        await preheat_and_soak(
            _make_db(), _make_printer("X2D"), _make_archive(bed_temperature=60), options={"ams_mapping": [1]}
        )
    return client


@pytest.mark.asyncio
async def test_a_refused_chamber_setpoint_fails_the_preheat():
    with pytest.raises(preheat.ChamberHeatRefused, match=r"45°C.*PLA/PETG/TPU"):
        await _run_refusal()


@pytest.mark.asyncio
async def test_a_refusal_left_from_an_earlier_setpoint_does_not_fail_this_one():
    """The stale -2 is cleared before the send; this setpoint is never refused, so the
    stage runs its full wait and soak (chamber stays cold) and returns."""
    client = await _run_refusal(stale=True, refuse_on_call=0)

    assert client.set_chamber_temperature.call_args_list[0].args == (45,)


@pytest.mark.asyncio
async def test_a_refusal_on_a_refresh_during_the_soak_still_fails():
    """The 60 s refresh re-sends set_ctt; a refusal there (filament loaded mid-soak)
    is the same refusal."""
    with pytest.raises(preheat.ChamberHeatRefused):
        await _run_refusal(refuse_on_call=20)
