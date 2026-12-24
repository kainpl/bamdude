"""A direct rack's hotends go with the slice (upstream #3987; G01·C01).

An H3C and a P3C are one slicer extruder with nine or seven hotends. Told the rack, Bambu
Studio puts each filament on a hotend it can print from (TPU 2.85 mm only on the TPU285 one);
without it the slice is for one Standard hotend, and no tray of a TPU285 hotend matches it.
Measured on the 02.09.02.65 CLI: ``research-artifacts/v141-g01-2026-12-24``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from backend.app.api.routes.library import _plan_preview
from backend.app.services.slice_nozzle_plan import (
    Hotend,
    HotendRack,
    PrinterNozzles,
    plan_rack,
    profile_extruders,
    read_printer_nozzles,
)
from backend.app.services.slicer_api import SIDECAR_RACK_VERSION, SlicerApiService
from backend.app.utils.direct_rack import RackHotend
from backend.tests.unit.services.test_slice_nozzle_plan_build import Service, filament, plan, request
from backend.tests.unit.services.test_slice_nozzle_plan_flow import H2C_VALUES, H2D_VALUES, H3C_VALUES, X1C_VALUES

H3C = profile_extruders(H3C_VALUES)
STD, HF, TPU = "standard", "high_flow", "tpu285"
ANY: frozenset[str] = frozenset()
PLA_NEEDS = frozenset({"Standard", "High Flow"})
TPU_NEEDS = frozenset({"TPU285"})
#: The report's rack: seven Standard, one TPU285, one Standard of another size.
REPORT = [(0.4, STD)] * 7 + [(0.4, TPU), (0.2, STD)]


def h3c(printer_id, hotends):
    positions = tuple(None if h is None else Hotend(*h) for h in hotends)
    return PrinterNozzles(printer_id, {}, tuple(p for p in positions if p), (), positions)


def rack_of(printers, needs=(ANY,), profile=H3C, slicer="bambu_studio", log=None):
    return plan_rack(profile, printers, needs, slicer=slicer, log=log if log is not None else [])


# --- what is read ------------------------------------------------------------------------


def test_the_profile_says_how_many_hotends_its_rack_holds():
    assert H3C.rack_slots == 9
    assert profile_extruders(H2C_VALUES).rack_slots == 6
    assert profile_extruders(H2D_VALUES).rack_slots == 0 and profile_extruders(X1C_VALUES).rack_slots == 0


def test_a_direct_rack_is_read_position_by_position():
    hotends = [
        RackHotend(addr=0, exists=True, diameter=0.4, flow="high_flow"),
        RackHotend(addr=1, exists=False),
        RackHotend(addr=2, exists=True, is_hotend=False, diameter=0.4, flow="standard"),
        RackHotend(addr=3, exists=True, diameter=0.4, flow=""),
    ]
    snapshot = SimpleNamespace(
        model="H3C",
        nozzle_diameters={},
        rack=SimpleNamespace(hotends=tuple(hotends)),
        layout=SimpleNamespace(direct_rack=True),
        sources=(),
    )
    manager = SimpleNamespace(
        peek_status=lambda _id: (SimpleNamespace(nozzles=[], nozzle_rack=[]), 0.0, False),
        get_feed_snapshot=lambda _id: snapshot,
    )
    assert read_printer_nozzles(manager, 1).positions == (Hotend(0.4, "high_flow"), None, None, Hotend(0.4, None))


# --- the rack sent -------------------------------------------------------------------------


def test_the_reports_rack_goes_out_in_rack_order():
    assert rack_of([h3c(4, REPORT)]) == HotendRack(
        printer_id=4,
        volume_types=("Standard",) * 7 + ("TPU285", "Standard"),
        diameters=("0.4",) * 8 + ("0.2",),
    )


@pytest.mark.parametrize(
    "position",
    [None, (0.4, None), (None, STD), (0.4, "e3d_high_flow")],
    ids=["no hotend", "flow not read", "size not read", "no variant in the profile"],
)
def test_a_position_with_nothing_to_slice_for_keeps_its_place(position):
    """Named at another size, which the slicer leaves out: the hotends after it keep their numbers."""
    rack = rack_of([h3c(1, [position, *REPORT[1:]])])
    assert rack.volume_types == ("Standard",) * 7 + ("TPU285", "Standard")
    assert rack.diameters == ("0.2",) + ("0.4",) * 7 + ("0.2",)


def test_the_place_kept_is_never_of_the_profiles_own_size():
    fine = profile_extruders({**H3C_VALUES, "nozzle_diameter": ["0.2"]})
    rack = rack_of([h3c(1, [None] + [(0.2, STD)] * 8)], profile=fine)
    assert rack.diameters == ("0.4",) + ("0.2",) * 8


def test_a_rack_without_the_profiles_size_is_not_sent():
    other_size = h3c(1, [(0.6, STD)] * 9)
    assert rack_of([other_size]) is None
    assert rack_of([other_size, h3c(2, REPORT)]).printer_id == 2


def test_a_rack_of_another_length_than_the_profiles_is_not_sent():
    log: list[str] = []
    assert rack_of([h3c(1, [(0.4, STD)] * 7)], log=log) is None
    assert any("7" in line and "9" in line for line in log)
    # Nothing heard from the printer yet.
    assert rack_of([h3c(1, [])]) is None


def test_the_first_printer_whose_rack_can_print_every_filament_is_taken():
    standard, with_tpu = h3c(1, [(0.4, STD)] * 9), h3c(2, REPORT)
    assert rack_of([standard, with_tpu], [TPU_NEEDS]).printer_id == 2
    assert rack_of([standard, with_tpu], [PLA_NEEDS]).printer_id == 1
    assert rack_of([standard, with_tpu], [PLA_NEEDS, TPU_NEEDS]).printer_id == 2
    # The needed hotend at another size is no such hotend.
    wrong_size = h3c(3, [(0.4, STD)] * 8 + [(0.2, TPU)])
    assert rack_of([wrong_size, with_tpu], [TPU_NEEDS]).printer_id == 2


def test_no_rack_with_the_needed_hotend_takes_the_first_and_says_so():
    log: list[str] = []
    assert rack_of([h3c(1, [(0.4, STD)] * 9), h3c(2, [(0.4, HF)] * 9)], [PLA_NEEDS, TPU_NEEDS], log=log).printer_id == 1
    assert any("filament 2" in line and "TPU285" in line for line in log)


def test_only_a_direct_rack_on_bambu_studio_is_sent():
    assert rack_of([h3c(1, REPORT)], slicer="orcaslicer") is None
    for values in (H2C_VALUES, H2D_VALUES, X1C_VALUES):
        assert rack_of([h3c(1, REPORT)], profile=profile_extruders(values)) is None
    assert rack_of([h3c(1, REPORT)], profile=None) is None


# --- the plan of one slice -----------------------------------------------------------------


class RackManager:
    """Printers with a direct rack; ``None`` in a rack is a dock without a hotend."""

    def __init__(self):
        self.snapshots = {}

    def add(self, printer_id, hotends):
        listed = tuple(
            RackHotend(addr=addr, exists=h is not None, diameter=h and h[0], flow=(h and h[1]) or "")
            for addr, h in enumerate(hotends)
        )
        self.snapshots[printer_id] = SimpleNamespace(
            model="H3C",
            nozzle_diameters={},
            rack=SimpleNamespace(hotends=listed),
            layout=SimpleNamespace(direct_rack=True),
            sources=(),
        )

    def peek_status(self, printer_id):
        if printer_id not in self.snapshots:
            return None, None, False
        return SimpleNamespace(connected=True, nozzles=[], nozzle_rack=[]), 0.0, False

    def get_feed_snapshot(self, printer_id):
        return self.snapshots[printer_id]


def tpu():
    return json.dumps(
        {
            "name": "Bambu TPU 75A(2.85mm) @BBL H3C",
            "filament_type": ["TPU"],
            "filament_id": "GFU06",
            "filament_extruder_variant": ["Direct Drive TPU285"],
        }
    )


def rack_service(version=SIDECAR_RACK_VERSION, answered=True):
    return Service(H3C_VALUES, health=(answered, version))


@pytest.fixture
async def farm(printer_factory):
    """Two H3Cs: the first with Standard hotends only, the second with the report's rack."""
    first = await printer_factory(name="h3c-a", model="H3C")
    second = await printer_factory(name="h3c-b", model="H3C")
    manager = RackManager()
    manager.add(first.id, [(0.4, STD)] * 9)
    manager.add(second.id, REPORT)
    return manager, first, second


async def test_a_slice_for_an_h3c_takes_the_rack_with_the_filaments_hotend(db_session, farm):
    manager, first, second = farm
    result = await plan(db_session, rack_service(), manager, filaments=[tpu()])
    assert result.rack.printer_id == second.id and "TPU285" in result.rack.volume_types
    # The extruder's flow comes from the rack: no list beside it.
    assert result.flow is None and result.flow_sources == ()
    assert (await plan(db_session, rack_service(), manager)).rack.printer_id == first.id
    assert any(f"printer {second.id}" in line for line in result.log)


async def test_an_archives_own_printer_gives_the_rack(db_session, farm):
    manager, _first, second = farm
    assert (await plan(db_session, rack_service(), manager, target=second.id)).rack.printer_id == second.id


async def test_a_flow_a_person_named_is_sent_and_no_rack(db_session, farm):
    """The CLI slices for the rack's own hotends whatever flow is named beside it (measured)."""
    manager, _first, _second = farm
    result = await plan(db_session, rack_service(), manager, req=request(flow=["High Flow"]))
    assert result.rack is None and result.flow == ("High Flow",)


async def test_an_older_sidecar_slices_as_before(db_session, farm):
    manager, first, _second = farm
    result = await plan(db_session, rack_service(SIDECAR_RACK_VERSION - 1), manager)
    assert result.rack is None
    assert result.flow == ("Standard",) and result.flow_sources == (("printer", first.id),)
    assert any("too old for the rack" in line for line in result.log)


async def test_a_sidecar_that_does_not_answer_is_sent_no_rack(db_session, farm):
    manager, _first, _second = farm
    result = await plan(db_session, rack_service(None, answered=False), manager)
    assert result.rack is None and result.flow is None


async def test_a_mixed_rack_alone_asks_the_sidecars_version(db_session, printer_factory):
    """Nothing else is sent for it: the flow of a rack of two classes is not planned."""
    printer = await printer_factory(name="h3c", model="H3C")
    manager = RackManager()
    manager.add(printer.id, REPORT)
    service = rack_service()
    result = await plan(db_session, service, manager)
    assert result.rack is not None and service.health_calls == 1
    old = await plan(db_session, rack_service(SIDECAR_RACK_VERSION - 1), manager)
    assert old.rack is None and old.flow is None


async def test_a_filament_side_stays_refused_on_a_rack(db_session, farm):
    manager, _first, _second = farm
    with pytest.raises(HTTPException) as raised:
        await plan(db_session, rack_service(), manager, req=request(fmap=[1]))
    assert raised.value.status_code == 422


async def test_the_preview_names_the_printer_whose_rack_is_sent(db_session, farm):
    manager, _first, second = farm
    preview = _plan_preview(await plan(db_session, rack_service(), manager, filaments=[tpu()]))
    (extruder,) = preview.extruders
    assert (extruder.source, extruder.flow) == ("rack", None)
    assert (extruder.printer_id, extruder.printer_name) == (second.id, "h3c-b")


# --- the wire ------------------------------------------------------------------------------


async def test_the_sidecar_is_sent_one_entry_per_hotend():
    seen = {}

    def handler(req):
        seen["body"] = req.content
        return httpx.Response(200, content=b"; gcode", headers={"x-print-time-seconds": "1"})

    service = SlicerApiService("http://sidecar", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    kwargs = {
        "model_bytes": b"solid x",
        "model_filename": "x.stl",
        "printer_profile_json": "{}",
        "process_profile_json": "{}",
        "filament_profile_jsons": [filament()],
    }
    await service.slice_with_profiles(
        **kwargs, hotend_rack=HotendRack(1, ("Standard", "TPU285", "Standard"), ("0.4", "0.4", "0.2"))
    )
    assert b'name="extruderNozzleCount"\r\n\r\n3\r\n' in seen["body"]
    assert b'name="extruderNozzleVolumeType"\r\n\r\nStandard,TPU285,Standard\r\n' in seen["body"]
    assert b'name="extruderNozzleDiameter"\r\n\r\n0.4,0.4,0.2\r\n' in seen["body"]
    assert b"nozzleVolumeType" not in seen["body"]
    await service.slice_with_profiles(**kwargs)
    assert b"extruderNozzle" not in seen["body"]
