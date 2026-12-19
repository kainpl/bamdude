"""D4 addressed PG data-policy gates, destructive only to TEST_POSTGRES_URL."""

import json
from datetime import datetime

import pytest
from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    text,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.core import schema_conform_repair as repair
from backend.app.core.schema_repair_state import (
    RESIDUALS,
    SchemaRepairPending,
    finish_attempt,
    put_record,
    read_record,
    write_pending,
)
from backend.app.core.schema_residual_retry import retry_data_residuals
from backend.tests.integration.postgres_shared_target import _postgres_target  # noqa: F401
from backend.tests.integration.test_postgres_scenarios import (
    _async_url,
    _pg_url,
    _wipe,
)

pytestmark = pytest.mark.postgres


@pytest.fixture
async def conn():
    url = _pg_url()
    # _wipe uses its own asyncio.run; do not invoke it inside our running loop.
    import asyncio

    await asyncio.to_thread(_wipe, url, all_objects=True)
    engine = create_async_engine(_async_url(url))
    async with engine.begin() as connection:
        yield connection
    await engine.dispose()


async def test_notification_permission_backfill_default_is_removed_without_changing_keys(conn):
    from backend.app.core.pg_schema_contract import default_key
    from backend.app.migrations import m255_notification_permission_default as migration

    await conn.exec_driver_sql(
        "CREATE TABLE api_keys (id integer PRIMARY KEY, can_send_notifications boolean NOT NULL DEFAULT false)"
    )
    await conn.exec_driver_sql("INSERT INTO api_keys VALUES (1, false), (2, true)")
    column_default = text(
        "SELECT column_default FROM information_schema.columns WHERE table_schema='public' "
        "AND table_name='api_keys' AND column_name='can_send_notifications'"
    )
    await migration.upgrade(conn)
    await migration.replay(conn)
    assert await conn.scalar(column_default) is None
    values = await conn.execute(text("SELECT can_send_notifications FROM api_keys ORDER BY id"))
    assert values.scalars().all() == [False, True]

    await conn.exec_driver_sql("ALTER TABLE api_keys ALTER COLUMN can_send_notifications SET DEFAULT true")
    await migration.replay(conn)
    assert default_key(await conn.scalar(column_default)) == ["boolean", "true"]


@pytest.mark.parametrize(
    "model_change",
    [
        "none",
        "unrelated",
        "same-table-unrelated",
        "legacy-record",
        "legacy-reflected-index",
        "changed-check",
        "changed-check-satisfied",
        "unknown-contract",
    ],
)
async def test_r5_proves_missing_guards_preserves_rows_and_targeted_retry_enforces(conn, model_change):
    models = MetaData()
    probe = Table(
        "d4_probe",
        models,
        Column("id", Integer, primary_key=True),
        Column("required", String(10), nullable=False),
        Column("code", String(10)),
        Column("value", Integer),
        Column("indexed", String(10)),
        UniqueConstraint("code"),
        CheckConstraint("value >= 0", name="ck_d4_value"),
    )
    Index("ix_d4_unique", probe.c.indexed, unique=True)
    await conn.execute(
        text(
            "CREATE TABLE d4_probe(id SERIAL PRIMARY KEY,required VARCHAR(10),code VARCHAR(10),value INTEGER,indexed VARCHAR(10))"
        )
    )
    await conn.execute(
        text("INSERT INTO d4_probe(required,code,value,indexed) VALUES(NULL,'same',-1,'same'),(NULL,'same',-1,'same')")
    )
    before = (await conn.execute(text("SELECT * FROM d4_probe ORDER BY id"))).all()
    await repair.columns(conn, models)
    await repair.unique(conn, models)
    await repair.model_indexes(conn, models)
    await repair.checks(conn, models)
    proofs = await repair.verify(conn, models)
    assert len(proofs) == 4 and {p["reason"] for p in proofs} == {
        "null_rows",
        "duplicate_identity_groups",
        "check_rows",
    }
    assert (await conn.execute(text("SELECT * FROM d4_probe ORDER BY id"))).all() == before
    debt = await write_pending(conn, models)
    await finish_attempt(conn, debt, proofs)
    if model_change == "unrelated":
        Table("later_release", models, Column("id", Integer, primary_key=True))
    elif model_change == "same-table-unrelated":
        probe.append_column(Column("later_column", String(8)))
    elif model_change == "legacy-record":
        # Existing candidate records predate the object-contract tag and
        # omitted False for NOT NULL. A harmless model addition must not
        # strand these records either.
        for proof in proofs:
            proof.pop("contract", None)
            if proof["object"].endswith(".nullable"):
                proof.pop("definition", None)
        await put_record(conn, RESIDUALS, {"version": 1, "entries": {p["object"]: p for p in proofs}})
        Table("later_release", models, Column("id", Integer, primary_key=True))
    elif model_change == "legacy-reflected-index":
        index = next(p["definition"] for p in proofs if p["object"] == "d4_probe.indexes.ix_d4_unique")
        index["include_columns"] = index["dialect_options"]["postgresql_include"]
        await put_record(conn, RESIDUALS, {"version": 1, "entries": {p["object"]: p for p in proofs}})
    elif model_change in ("changed-check", "changed-check-satisfied"):
        con = next(c for c in probe.constraints if isinstance(c, CheckConstraint))
        probe.constraints.remove(con)
        probe.append_constraint(CheckConstraint("value > 10", name="ck_d4_value"))
    elif model_change == "unknown-contract":
        for proof in proofs:
            proof["contract"] = "d4-data-future-v99"
        await put_record(conn, RESIDUALS, {"version": 1, "entries": {p["object"]: p for p in proofs}})
    # Corrections belong to the domain/operator. Retry only restores guards.
    await conn.execute(text("UPDATE d4_probe SET required='known',code=id::text,value=1,indexed=id::text"))
    if model_change == "changed-check-satisfied":
        # Removing the definition gate must not hide behind failing new data:
        # the incompatible new CHECK could now be installed successfully.
        await conn.execute(text("UPDATE d4_probe SET value=20"))
    corrected = (await conn.execute(text("SELECT * FROM d4_probe ORDER BY id"))).all()
    before_retry = json.dumps(await repair._inventory(conn), sort_keys=True, default=str)
    await retry_data_residuals(conn, models)
    entries = (await read_record(conn, RESIDUALS))["entries"]
    if model_change == "unknown-contract":
        assert entries == {p["object"]: p for p in proofs}
        assert json.dumps(await repair._inventory(conn), sort_keys=True, default=str) == before_retry
        assert (await conn.execute(text("SELECT * FROM d4_probe ORDER BY id"))).all() == corrected
        return
    if model_change in ("changed-check", "changed-check-satisfied"):
        assert set(entries) == {"d4_probe.check.ck_d4_value"}
        assert entries["d4_probe.check.ck_d4_value"]["definition"]["sqltext"] == "value >= 0"
    else:
        assert entries == {}
    if model_change == "none":
        assert await repair.verify(conn, models, fresh=True) == []
    assert (await conn.execute(text("SELECT * FROM d4_probe ORDER BY id"))).all() == corrected
    for statement in (
        "INSERT INTO d4_probe(required) VALUES(NULL)",
        "INSERT INTO d4_probe(required,code) VALUES('x','1')",
        "INSERT INTO d4_probe(required,value) VALUES('x',-1)",
        "INSERT INTO d4_probe(required,indexed) VALUES('x','1')",
    ):
        if model_change in ("changed-check", "changed-check-satisfied") and "value)" in statement:
            continue
        with pytest.raises(IntegrityError):
            async with conn.begin_nested():
                await conn.execute(text(statement))


async def test_residual_cannot_excuse_present_unique_on_another_column(conn):
    models = MetaData()
    Table(
        "d4_edge",
        models,
        Column("id", Integer, primary_key=True),
        Column("wanted", Integer),
        Column("other", Integer),
        UniqueConstraint("wanted", name="uq_d4_edge"),
    )
    await conn.execute(
        text(
            "CREATE TABLE d4_edge(id SERIAL PRIMARY KEY,wanted INTEGER,other INTEGER,"
            "CONSTRAINT uq_d4_edge UNIQUE(other))"
        )
    )
    await conn.execute(text("INSERT INTO d4_edge(wanted,other) VALUES(1,1),(1,2)"))
    before = (await conn.execute(text("SELECT * FROM d4_edge ORDER BY id"))).all()
    with pytest.raises(SchemaRepairPending, match="unverified_schema_objects"):
        await repair.verify(conn, models)
    assert (await conn.execute(text("SELECT * FROM d4_edge ORDER BY id"))).all() == before


@pytest.mark.parametrize("set_null", [False, True])
async def test_r7_preserves_existing_fk_detach_and_purge_before_classification(conn, set_null):
    models = MetaData()
    Table("d4_parent", models, Column("id", Integer, primary_key=True))
    Table(
        "d4_child",
        models,
        Column("id", Integer, primary_key=True),
        Column("parent_id", Integer, ForeignKey("d4_parent.id", ondelete="SET NULL" if set_null else "CASCADE")),
    )
    await conn.execute(text("CREATE TABLE d4_parent(id SERIAL PRIMARY KEY)"))
    await conn.execute(text("CREATE TABLE d4_child(id SERIAL PRIMARY KEY,parent_id INTEGER)"))
    await conn.execute(text("INSERT INTO d4_parent(id) VALUES(1)"))
    await conn.execute(text("INSERT INTO d4_child(id,parent_id) VALUES(1,1),(2,999)"))
    await repair.foreign_keys(conn, models)
    assert (await conn.execute(text("SELECT id,parent_id FROM d4_child ORDER BY id"))).all() == (
        [(1, 1), (2, None)] if set_null else [(1, 1)]
    )
    assert await repair.verify(conn, models, fresh=True) == []


async def test_unknown_check_definition_is_hard_not_a_data_residual(conn):
    models = MetaData()
    Table(
        "d4_probe",
        models,
        Column("id", Integer, primary_key=True),
        Column("value", Integer),
        CheckConstraint("value >= 0", name="ck_d4_value"),
    )
    await conn.execute(
        text("CREATE TABLE d4_probe(id SERIAL PRIMARY KEY,value INTEGER,CONSTRAINT ck_d4_value CHECK(value>-5))")
    )
    await conn.execute(text("INSERT INTO d4_probe(value) VALUES(-1)"))
    with pytest.raises(SchemaRepairPending, match="unverified_schema_objects"):
        await repair.verify(conn, models)


@pytest.mark.parametrize("partner", ["missing", "canonical", "approved", "renamed", "partial", "invalid", "unready"])
async def test_retained_missing_unique_requires_its_exact_active_partner(conn, partner):
    models = MetaData()
    Table(
        "kprofile_notes",
        models,
        Column("id", Integer, primary_key=True),
        Column("filament_calibration_id", Integer),
        UniqueConstraint("filament_calibration_id"),
    )
    await conn.execute(text("CREATE TABLE kprofile_notes(id SERIAL PRIMARY KEY,filament_calibration_id INTEGER)"))
    if partner == "canonical":
        await conn.execute(
            text(
                "ALTER TABLE kprofile_notes ADD CONSTRAINT kprofile_notes_filament_calibration_id_key UNIQUE(filament_calibration_id)"
            )
        )
    elif partner != "missing":
        name = "unapproved_partner" if partner == "renamed" else "uq_kprofile_notes_fc"
        predicate = " WHERE filament_calibration_id IS NOT NULL" if partner == "partial" else ""
        await conn.execute(text(f"CREATE UNIQUE INDEX {name} ON kprofile_notes(filament_calibration_id){predicate}"))
        if partner in ("invalid", "unready"):
            flag = "indisvalid" if partner == "invalid" else "indisready"
            await conn.execute(
                text(f"UPDATE pg_index SET {flag}=false WHERE indexrelid='uq_kprofile_notes_fc'::regclass")
            )
    if partner in ("approved", "canonical"):
        assert await repair.verify(conn, models) == []
        with pytest.raises(IntegrityError):
            async with conn.begin_nested():
                await conn.execute(text("INSERT INTO kprofile_notes(filament_calibration_id) VALUES(7),(7)"))
    else:
        with pytest.raises(SchemaRepairPending, match="unverified_schema_objects"):
            await repair.verify(conn, models)


async def test_portable_omissions_are_current_snapshot_proofs_not_stored_notes(conn):
    from backend.app.core.db_portable import _portable_metadata
    from backend.app.core.schema_portable_residuals import adapt_portable

    models = MetaData()
    Table("d4_probe", models, Column("id", Integer, primary_key=True), Column("value", Integer, nullable=False))
    await conn.execute(text("CREATE TABLE d4_probe(id SERIAL PRIMARY KEY,value INTEGER)"))
    await conn.execute(text("INSERT INTO d4_probe(value) VALUES(NULL)"))
    before = str(models.tables["d4_probe"].c.value.nullable)
    portable = _portable_metadata(models)
    proofs = await adapt_portable(conn, portable, models)
    assert len(proofs) == 1 and portable.tables["d4_probe"].c.value.nullable is True
    assert str(models.tables["d4_probe"].c.value.nullable) == before == "False"
    await conn.execute(text("UPDATE d4_probe SET value=1"))
    # A persisted residual would now be stale. It cannot justify omission.
    portable = _portable_metadata(models)
    assert await adapt_portable(conn, portable, models) == []
    assert portable.tables["d4_probe"].c.value.nullable is False


def canonical_check_cases():
    from backend.app.core.database import Base, import_all_models

    import_all_models()
    witnesses = {
        "ck_aq_return_publication": (
            {"returned_at": datetime(2026, 1, 1), "ordinal": None},
            {"returned_at": None, "ordinal": None},
        ),
        "ck_aq_unsent_return_ordinal": ({"ordinal": 0}, {"ordinal": 1}),
        "ck_energy_price_history_source": ({"source": "unknown"}, {"source": "manual"}),
        # m317/m318: a valuation belongs to a printer or to a stock instance, never both or neither.
        "ck_asset_valuations_subject": (
            {"printer_id": None, "instance_id": None},
            {"printer_id": 1, "instance_id": None},
        ),
        "ck_asset_valuations_kind": ({"kind": "bad"}, {"kind": "commission"}),
        "ck_asset_valuations_basis": ({"basis": "bad"}, {"basis": "hours"}),
        # m318: what a print wore of an accessory or a part, and a part's price waiting on a carrier.
        "ck_print_wear_rows_basis": ({"basis": "bad"}, {"basis": "grams"}),
        "ck_print_wear_rows_amount": ({"amount": -1}, {"amount": None}),
        "ck_pending_carrier_prices_state": ({"state": "bad"}, {"state": "pending"}),
        "ck_pending_carrier_prices_amount": ({"amount": 0}, {"amount": 1}),
        "ck_stock_items_reserved_le_on_hand": ({"reserved": 1, "on_hand": 0}, {"reserved": 0, "on_hand": 0}),
        "ck_ha_history_one_owner": (
            {"printer_sensor_id": None, "location_sensor_id": None},
            {"printer_sensor_id": 1, "location_sensor_id": None},
        ),
        "ck_auto_link_requires_verified_email_claim": (
            {"auto_link_existing_accounts": True, "email_claim": "email", "require_email_verified": False},
            {"auto_link_existing_accounts": False, "email_claim": "email", "require_email_verified": False},
        ),
        "ck_oidc_icon_triplet_co_null": (
            {"icon_data": b"x", "icon_content_type": None, "icon_etag": None},
            {"icon_data": None, "icon_content_type": None, "icon_etag": None},
        ),
        "ck_library_file_versions_origin": ({"origin": "sidecar"}, {"origin": "upload"}),
        "ck_plate_renders_sha256": ({"file_sha256": ""}, {"file_sha256": "a" * 64}),
        "ck_plate_renders_status": ({"status": "bad"}, {"status": "pending"}),
        "ck_plate_renders_phase": ({"phase": "bad"}, {"phase": "render"}),
        "ck_plate_render_objects_method": ({"method": "bad"}, {"method": "toolpath"}),
        "ck_queue_sources_sha256_length": ({"sha256": ""}, {"sha256": "a" * 64}),
        "ck_queue_sources_format": ({"format": "bad"}, {"format": "3mf"}),
        "ck_queue_sources_state": ({"state": "bad"}, {"state": "ready"}),
        "ck_smart_sensor_binding_one_target": (
            {"printer_id": None, "printer_location_id": None, "storage_location_id": None},
            {"printer_id": 1, "printer_location_id": None, "storage_location_id": None},
        ),
        "ck_spoolman_kp_extruder_range": ({"extruder": 2}, {"extruder": 0}),
        "ck_spoolman_slot_ams_id_range": ({"ams_id": 8}, {"ams_id": 0}),
        # m272: the tray bound depends on the unit (4-8 only for a rack AMS / an external input).
        "ck_spoolman_slot_tray_id_range": ({"ams_id": 0, "tray_id": 4}, {"ams_id": 0, "tray_id": 0}),
        "ck_stock_issue_lines_quantity": ({"quantity": 0}, {"quantity": 1}),
        "ck_stock_write_off_lines_quantity": ({"quantity": 0}, {"quantity": 1}),
        # m304: a 3D Filament Profiles link names exactly one inventory's spool.
        "ck_threedfp_spool_links_one_inventory": (
            {"spool_id": None, "spoolman_spool_id": None},
            {"spool_id": 1, "spoolman_spool_id": None},
        ),
    }
    checks = [
        c
        for table in Base.metadata.tables.values()
        for c in table.constraints
        if isinstance(c, CheckConstraint) and c.name
    ]
    cases = []
    for con in checks:
        # The remaining canonical checks are the explicitly simple numeric
        # nonnegative counters; refuse a new expression without a witness.
        if con.name not in witnesses:
            import re

            match = re.fullmatch(r"([a-z_]+) >= 0", str(con.sqltext))
            assert match, (con.name, str(con.sqltext))
            witnesses[con.name] = ({match[1]: -1}, {match[1]: 0})
        cases.append((con, *witnesses[con.name]))
    assert {c.name for c in checks} == set(witnesses)
    return sorted(cases, key=lambda c: c[0].name)


@pytest.mark.parametrize(
    "definition,bad,good", canonical_check_cases(), ids=lambda v: v.name if isinstance(v, CheckConstraint) else None
)
async def test_each_canonical_named_check_has_a_real_data_residual_and_targeted_repair(conn, definition, bad, good):
    # Isolate only the relevant typed columns of the REAL model definition.
    # Other required fields/FKs must not mask this CHECK's data failure.
    models = MetaData()
    table = Table(
        definition.table.name,
        models,
        *(Column(name, definition.table.c[name].type, nullable=True) for name in bad),
        CheckConstraint(str(definition.sqltext), name=definition.name),
    )
    actual = Table(table.name, MetaData(), *(Column(name, definition.table.c[name].type) for name in bad))
    await conn.run_sync(lambda s: actual.create(s))
    await conn.execute(actual.insert().values(**bad))
    before = (await conn.execute(actual.select())).all()
    await repair.checks(conn, models)
    proofs = await repair.verify(conn, models)
    assert len(proofs) == 1 and proofs[0]["count"] == 1 and proofs[0]["reason"] == "check_rows"
    assert (await conn.execute(actual.select())).all() == before
    debt = await write_pending(conn, models)
    await finish_attempt(conn, debt, proofs)
    await conn.execute(actual.update().values(**good))
    await retry_data_residuals(conn, models)
    assert (await read_record(conn, RESIDUALS))["entries"] == {}
    assert await repair.verify(conn, models, fresh=True) == []
    with pytest.raises(IntegrityError) as caught:
        async with conn.begin_nested():
            await conn.execute(actual.insert().values(**bad))
    assert caught.value.orig.sqlstate == "23514"
