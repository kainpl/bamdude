"""Spools and spool usage: the inventory's own figures, from the journal of the active mode."""

from datetime import datetime

import pytest

from backend.app.models.settings import Settings
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.models.spool_usage_history import SpoolUsageHistory
from backend.app.models.spoolman_usage_history import SpoolmanUsageHistory
from backend.app.services import spoolman_usage_history
from backend.app.services.mcp_reads.filament import SpoolsInput, SpoolUsageInput, aggregate_spool_usage, list_spools
from backend.tests.integration.test_mcp_reports_prints import grant

pytestmark = pytest.mark.integration


async def spools(db, access=None, **args):
    return await list_spools(db, access or grant(), SpoolsInput(**args), "test")


async def usage(db, access=None, **args):
    args.setdefault("timezone", "UTC")
    return await aggregate_spool_usage(db, access or grant(), SpoolUsageInput(**args), "test")


async def test_spool_remaining_equals_inventory(committing_client, db_session, printer_factory):
    printer = await printer_factory()
    spool = Spool(material="PLA", subtype="Matte", brand="Acme", color_name="Red", rgba="FF0000FF")
    spool.label_weight, spool.weight_used, spool.cost_per_kg = 1000, 237.5, 20.0
    empty = Spool(material="PETG", brand="Acme")
    empty.label_weight, empty.weight_used = 1000, 1200
    db_session.add_all([spool, empty])
    await db_session.flush()
    db_session.add(SpoolAssignment(spool_id=spool.id, printer_id=printer.id, ams_id=0, tray_id=2))
    await db_session.commit()
    rows = {row["id"]: row for row in (await spools(db_session)).data["spools"]}
    screen = {row["id"]: row for row in (await committing_client.get("/api/v1/inventory/spools")).json()}
    for spool_id, row in rows.items():
        shown = screen[spool_id]
        assert row["remaining_g"] == max(0, shown["label_weight"] - shown["weight_used"])
    assert rows[empty.id]["remaining_g"] == 0
    first = rows[spool.id]
    assert first["remaining_g"] == 762.5
    assert (first["material"], first["subtype"], first["brand"], first["color_name"]) == ("PLA", "Matte", "Acme", "Red")
    assert first["color_hex"] == "FF0000FF"
    assert first["label_weight_g"] == 1000
    assert first["cost_per_kg"] == 20.0
    assert first["location"] == {"printer_id": printer.id, "ams_id": 0, "tray_id": 2}
    assert rows[empty.id]["location"] is None
    assert first["archived"] is False


async def test_archived_spools_hidden_by_default(db_session):
    kept = Spool(material="PLA")
    gone = Spool(material="PLA", archived_at=datetime(2026, 11, 1))
    db_session.add_all([kept, gone])
    await db_session.commit()
    assert [row["id"] for row in (await spools(db_session)).data["spools"]] == [kept.id]
    everything = (await spools(db_session, include_archived=True)).data["spools"]
    assert {row["id"]: row["archived"] for row in everything} == {kept.id: False, gone.id: True}
    assert [row["id"] for row in (await spools(db_session, material="pla", include_archived=True)).data["spools"]]


async def test_usage_by_material_and_month(db_session, printer_factory):
    printer = await printer_factory()
    pla = Spool(material="PLA", brand="Acme")
    petg = Spool(material="PETG", brand="Other")
    db_session.add_all([pla, petg])
    await db_session.flush()
    db_session.add_all(
        [
            SpoolUsageHistory(
                spool_id=pla.id, printer_id=printer.id, weight_used=10, cost=0.2, created_at=datetime(2026, 9, 3)
            ),
            SpoolUsageHistory(
                spool_id=pla.id, printer_id=printer.id, weight_used=15, cost=None, created_at=datetime(2026, 10, 3)
            ),
            SpoolUsageHistory(
                spool_id=petg.id, printer_id=printer.id, weight_used=5, cost=0.1, created_at=datetime(2026, 10, 9)
            ),
            # An AMS weight sync corrects the spool's ledger; it is no print's consumption.
            SpoolUsageHistory(
                spool_id=pla.id,
                printer_id=printer.id,
                weight_used=99,
                status="ams_sync",
                created_at=datetime(2026, 10, 9),
            ),
        ]
    )
    await db_session.commit()
    result = await usage(db_session, group_by=["material", "month"])
    assert result.data["source"] == "inventory"
    groups = {(g["key"]["material"], g["key"]["month"]): g["metrics"] for g in result.data["groups"]}
    assert groups == {
        ("PETG", "2026-10"): {"grams": 5, "cost": 0.1, "cost_unknown_rows": 0, "rows": 1},
        ("PLA", "2026-09"): {"grams": 10, "cost": 0.2, "cost_unknown_rows": 0, "rows": 1},
        ("PLA", "2026-10"): {"grams": 15, "cost": 0, "cost_unknown_rows": 1, "rows": 1},
    }
    assert result.data["totals"]["grams"] == 30
    scoped = await usage(db_session, grant(printer_ids=frozenset({printer.id + 1})), group_by=["material"])
    assert scoped.data["groups"] == []
    by_spool = await usage(db_session, group_by=["spool"])
    labels = {g["key"]["spool"]: g["labels"]["spool"] for g in by_spool.data["groups"]}
    assert labels[pla.id] == "Acme PLA"


async def test_spoolman_mode_lists_no_spools_and_reads_local_usage(db_session, printer_factory):
    printer = await printer_factory()
    db_session.add_all(
        [Settings(key="spoolman_enabled", value="true"), Settings(key="spoolman_url", value="http://spoolman.test")]
    )
    db_session.add(Spool(material="PLA"))
    await db_session.commit()
    token = await spoolman_usage_history.source_token(db_session)
    db_session.add_all(
        [
            SpoolmanUsageHistory(
                source_token=token,
                spoolman_spool_id=7,
                printer_id=printer.id,
                weight_used=12,
                cost=0.5,
                material="ASA",
                brand="Acme",
                color_name="Black",
                created_at=datetime(2026, 11, 2),
            ),
            SpoolmanUsageHistory(
                source_token="another-spoolman",
                spoolman_spool_id=7,
                printer_id=printer.id,
                weight_used=1000,
                created_at=datetime(2026, 11, 2),
            ),
        ]
    )
    await db_session.commit()
    listed = await spools(db_session)
    assert listed.data["spools"] == []
    assert listed.coverage.complete is False
    assert "spoolman_mode" in listed.coverage.missing
    result = await usage(db_session, group_by=["material"])
    assert result.data["source"] == "spoolman"
    [group] = result.data["groups"]
    assert group["key"] == {"material": "ASA"}
    assert group["metrics"]["grams"] == 12
