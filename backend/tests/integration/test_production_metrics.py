"""Production exporter reads the real ledgers without changing production."""

import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy import delete, event, select

from backend.app.api.routes.metrics import format_labels
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.project_line import ProjectLine
from backend.app.models.settings import Settings
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.models.spool_usage_history import SpoolUsageHistory
from backend.app.services import order_metrics, production_metrics
from backend.tests.integration.test_workshop_stock_plan_regressions import archive, shop  # noqa: F401

pytestmark = pytest.mark.integration


def capture():
    samples = {}

    def emit(name, help_text, value, **labels):
        key = name, tuple(sorted(labels.items()))
        assert key not in samples, f"duplicate series: {key}"
        samples[key] = value

    def get(name, **labels):
        return samples[name, tuple(sorted(labels.items()))]

    return emit, get, samples


async def test_shipping_counts_notes_once_and_distinguishes_unpriced_from_free(db_session):
    from uuid import uuid4

    from backend.app.models.stock_issue import NpBooking, StockIssue

    now = datetime(2026, 10, 1, 8)
    for idx, (age, amount) in enumerate([(0, None), (2, 0), (10, 24501), (31, 9000), (0, 500)]):
        number = str(20450000000001 + idx) if idx != 4 else None
        issue = StockIssue(waybill=number, units=500, created_at=now - timedelta(days=age))
        db_session.add(issue)
        await db_session.flush()
        db_session.add(
            NpBooking(
                issue_id=issue.id,
                waybill=number,
                operation=str(uuid4()),
                owner=str(uuid4()),
                places=5,
                request_data={"estimate": {"cost_uah": "777"}},
                sender_kopecks=amount,
            )
        )
    await db_session.flush()
    emit, get, samples = capture()
    await production_metrics.parcel_metrics(db_session, emit, now)
    assert len(samples) == 9
    assert all(label[0] == "window" for _, labels in samples for label in labels)
    assert math.isnan(get("shipping_window_sender_expense_uah", window="24h"))
    assert get("shipping_window_sender_expense_uah", window="7d") == 0
    assert get("shipping_window_sender_expense_uah", window="30d") == 245.01
    assert get("shipping_window_dispatches", window="30d") == 3
    assert get("shipping_window_unknown_expense", window="30d") == 1


async def test_output_sums_known_estimates_and_reports_coverage_by_review(db_session, shop):
    now = datetime(2026, 12, 23, 12)

    async def add(age, grams, bad=0, checked=True, status="completed", **fields):
        row, _ = await archive(db_session, shop, status=status, quantities=(2, 1))
        row.quantity = 3
        row.defective_count = bad
        row.filament_used_grams = grams
        row.completed_at = now - timedelta(hours=age)
        row.outcome_checked_at = now if checked else None
        for name, value in fields.items():
            setattr(row, name, value)

    await add(24, 30, bad=1)
    await add(2, None, bad=3)
    await add(1, 12, checked=False, bad=1)
    await add(168, 1.5)
    await add(720, None)
    await add(36, 0, checked=False)
    await add(1, 999, status="failed")
    await add(1, 999, status="cancelled")
    await add(1, 999, deleted_at=now)
    await add(1, 999, is_calibration=True)
    await add(1, 999, extra_data={"dispatch_aborted": True})
    await add(-1, 999)
    await add(721, 999)
    await db_session.flush()
    emit, get, _ = capture()
    await production_metrics.print_cost_metrics(db_session, emit, now)
    metric = "print_output_window_estimated_grams"
    assert get("print_output_window_prints", window="24h", review="checked") == 2
    assert get("print_output_window_prints", window="24h", review="unchecked") == 1
    assert get(metric, window="24h", review="checked") == 20
    assert get(metric, window="24h", review="unchecked") == 8
    assert get(metric, window="7d", review="checked") == 21.5
    known = "print_output_window_known_prints"
    assert get(known, window="24h", review="checked") == 2  # Fully rejected plate contributes zero.
    assert get("print_output_window_prints", window="7d", review="unchecked") == 2
    assert get(known, window="7d", review="unchecked") == 1
    assert get(metric, window="7d", review="unchecked") == 8
    assert get("print_output_window_prints", window="30d", review="checked") == 4
    assert get(known, window="30d", review="checked") == 3
    assert get(metric, window="30d", review="checked") == 21.5
    emit, get, _ = capture()
    await production_metrics.print_cost_metrics(db_session, emit, now + timedelta(days=40))
    assert get(metric, window="24h", review="checked") == 0
    assert get(known, window="24h", review="checked") == 0


async def test_print_cost_windows_follow_ended_archives_and_distinguish_missing_from_zero(db_session, shop):
    now = datetime(2026, 12, 23, 12)

    async def add(age, status="completed", **fields):
        row, _ = await archive(db_session, shop, status=status, quantities=(2, 1))
        row.completed_at = now - timedelta(hours=age) if age is not None else None
        for name, value in fields.items():
            setattr(row, name, value)

    await add(24, cost=10.75, energy_cost=0, wear_cost=2, wear_printer_cost=1)
    await add(12, "failed", cost=1.25)
    await add(10)
    await add(168, "cancelled", energy_cost=4)
    await add(720, wear_cost=7)
    await add(721, cost=999)
    await add(-1, cost=999)
    await add(None, cost=999)
    await add(2, "printing", cost=999)
    await add(2, deleted_at=now, cost=999)
    await add(2, extra_data={"dispatch_aborted": True}, cost=999)
    await db_session.flush()
    emit, get, samples = capture()
    await production_metrics.print_cost_metrics(db_session, emit, now)
    assert len(samples) == 27 + 3 * 2 * 3
    assert get("print_cost_window_prints", window="24h") == 3
    for component, amount, count in [("filament", 12, 2), ("energy", 0, 1), ("wear", 2, 1), ("total", 14, 2)]:
        assert get("print_cost_window_amount", window="24h", component=component) == amount
        assert get("print_cost_window_known_prints", window="24h", component=component) == count
    assert get("print_cost_window_amount", window="7d", component="total") == 18
    assert get("print_cost_window_amount", window="30d", component="total") == 25


async def test_unpriced_print_is_counted_without_inventing_cost(db_session, shop):
    now = datetime(2026, 12, 23, 12)
    row, _ = await archive(db_session, shop, status="completed", quantities=(2, 1))
    row.completed_at = now
    await db_session.flush()
    emit, get, _ = capture()
    await production_metrics.print_cost_metrics(db_session, emit, now)
    assert get("print_cost_window_prints", window="24h") == 1
    for component in ("filament", "energy", "wear", "total"):
        assert math.isnan(get("print_cost_window_amount", window="24h", component=component))
        assert get("print_cost_window_known_prints", window="24h", component=component) == 0


async def test_stock_and_rolling_usage_match_existing_accounting(db_session, printer_factory):
    printer = await printer_factory()
    now = datetime(2026, 11, 24, 18)
    spools = [
        Spool(material="PETG", label_weight=3000, weight_used=0),
        Spool(material="PETG", label_weight=3000, weight_used=0),
        Spool(material="PETG", label_weight=3000, weight_used=4000),
        Spool(material="PETG", label_weight=3000, weight_used=400, archived_at=now),
    ]
    db_session.add_all(spools)
    await db_session.flush()
    db_session.add(SpoolAssignment(spool_id=spools[2].id, printer_id=printer.id, ams_id=255, tray_id=0))
    for age, grams, status in (
        (0, 100, "completed"),
        (2, 30, "failed"),
        (8, 50, "legacy"),
        (31, 999, "completed"),
        (-1, 888, "completed"),
        (0, -15, "ams_sync"),
        (0, 20, "runout"),
    ):
        db_session.add(
            SpoolUsageHistory(
                spool_id=spools[2].id,
                printer_id=printer.id,
                weight_used=grams,
                status=status,
                created_at=now - timedelta(days=age),
            )
        )
    await db_session.commit()
    emit, get, _ = capture()
    await production_metrics.stock_metrics(db_session, emit)
    await production_metrics.usage_metrics(db_session, emit, now)
    assert get("stock_full_spools") == 2
    assert get("stock_full_grams") == 6000
    assert get("inventory_remaining_grams") == 6000
    assert get("inventory_overdrawn_spools") == 1
    assert get("assigned_spool_balance_grams", printer_id=str(printer.id), ams_id="255", tray_id="0") == -1000
    for window, expected in (("24h", 100), ("7d", 130), ("30d", 180)):
        assert (
            get("accounted_filament_window_grams", printer_id=str(printer.id), kind="print", window=window) == expected
        )
    assert (
        get("accounted_filament_window_grams", printer_id=str(printer.id), kind="service_adjustment", window="24h") == 5
    )
    assert get("accounted_filament_window_grams", printer_id="unassigned", kind="print", window="24h") == 0


async def test_rolling_usage_keeps_deleted_sqlite_printer_history(db_session, printer_factory):
    printer = await printer_factory()
    printer_id = printer.id
    spool = Spool(material="PETG", label_weight=3000, weight_used=58)
    db_session.add(spool)
    await db_session.flush()
    now = datetime(2026, 11, 25, 12)
    for days, grams, status in ((0, 10, "completed"), (2, 20, "failed"), (8, 30, "completed"), (0, -2, "ams_sync")):
        db_session.add(
            SpoolUsageHistory(
                spool_id=spool.id,
                printer_id=printer_id,
                weight_used=grams,
                status=status,
                created_at=now - timedelta(days=days),
            )
        )
    await db_session.commit()
    # SQLite keeps the stored printer ID when FK actions are disabled.
    await db_session.execute(delete(Printer).where(Printer.id == printer_id))
    await db_session.commit()

    emit, get, _ = capture()
    await production_metrics.usage_metrics(db_session, emit, now)
    metric = "accounted_filament_window_grams"
    for window, expected in (("24h", 10), ("7d", 30), ("30d", 60)):
        assert get(metric, printer_id=str(printer_id), kind="print", window=window) == expected
        assert get(metric, printer_id=str(printer_id), kind="service_adjustment", window=window) == -2
        assert get(metric, printer_id="unassigned", kind="print", window=window) == 0


async def test_orders_preserve_qc_recounts_ui_units_and_do_not_write(db_session, committing_client, shop):
    checked, _ = await archive(db_session, shop, status="completed", quantities=(12, 4), defects=(3, 1))
    checked.outcome_checked_at = datetime.now(timezone.utc).replace(tzinfo=None)
    await archive(db_session, shop, status="completed", quantities=(6, 2))
    await archive(db_session, shop, status="failed", quantities=(99, 99), defects=(2, 0))
    await archive(db_session, shop, status="printing", quantities=(3, 1))
    line = await db_session.get(ProjectLine, shop["line"])
    line.part_count_adjustments = {str(shop["a"].id): -1}
    await db_session.commit()
    statements = []

    def observe(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().split(None, 1)[0].upper() in {"INSERT", "UPDATE", "DELETE"}:
            statements.append(statement)

    emit, get, _ = capture()
    engine = db_session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", observe)
    try:
        await production_metrics.collect_production_metrics(
            db_session, emit, SimpleNamespace(get_client=lambda _: None)
        )
        assert not db_session.dirty
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert statements == []
    labels = {"order_id": str(shop["order"]), "line_id": str(shop["line"]), "part_id": str(shop["a"].id)}
    for quantity, expected in (("checked_net", 9), ("unchecked_net", 6), ("recount_adjustment", -1), ("ui_usable", 14)):
        assert get("order_part_pieces", **labels, quantity=quantity) == expected
    assert get("order_recorded_defective_pieces", order_id=str(shop["order"])) == 6
    assert get("order_unchecked_archives", order_id=str(shop["order"])) == 1
    ui = (await committing_client.get(f"/api/v1/projects/{shop['order']}")).json()
    for quantity, expected in (
        ("ui_printed", ui["lines"][0]["units_printed"]),
        ("ui_remaining", ui["figures"]["remaining"]),
    ):
        assert (
            get(
                "order_line_units",
                order_id=str(shop["order"]),
                line_id=str(shop["line"]),
                unit="product_units",
                quantity=quantity,
            )
            == expected
        )


async def test_pooled_quality_is_not_reattributed_twice(db_session, shop, monkeypatch):
    db_session.add(ProjectLine(project_id=shop["order"], product_id=shop["a"].product_id, quantity=10))
    await db_session.flush()
    first, _ = await archive(db_session, shop, status="completed", quantities=(30, 10))
    second, _ = await archive(db_session, shop, status="completed", quantities=(6, 2))
    first.project_line_id = second.project_line_id = None
    second.outcome_checked_at = datetime.now(timezone.utc).replace(tzinfo=None)
    await db_session.commit()
    traced = Mock(wraps=order_metrics.attribute)
    monkeypatch.setattr(order_metrics, "attribute", traced)
    emit, _, samples = capture()
    await production_metrics.order_metrics_snapshot(db_session, emit)
    assert traced.call_count == 1
    assert (
        sum(
            v
            for (name, labels), v in samples.items()
            if name == "order_part_pieces" and dict(labels)["quantity"] in ("checked_net", "unchecked_net")
        )
        == 48
    )


async def test_missing_part_rows_are_unknown_and_reader_limit_omits_details(db_session, shop, monkeypatch):
    row, _ = await archive(db_session, shop, status="completed", quantities=(3, 1))
    await db_session.execute(delete(PrintArchivePart).where(PrintArchivePart.archive_id == row.id))
    await db_session.commit()
    emit, get, _ = capture()
    await production_metrics.order_metrics_snapshot(db_session, emit)
    assert get("order_quality_coverage_complete", order_id=str(shop["order"])) == 0
    assert math.isnan(get("order_recorded_defective_pieces", order_id=str(shop["order"])))
    assert math.isnan(
        get(
            "order_part_pieces",
            order_id=str(shop["order"]),
            line_id=str(shop["line"]),
            part_id=str(shop["a"].id),
            quantity="checked_net",
        )
    )
    monkeypatch.setattr(production_metrics, "MAX_ARCHIVES", 0)
    emit, get, samples = capture()
    await production_metrics.order_metrics_snapshot(db_session, emit)
    assert get("order_details_available") == 0
    assert get("active_orders") == 1
    assert not any(name == "order_line_units" for name, _ in samples)


async def test_both_queue_tiers_pause_maintenance_and_unknown_telemetry(db_session, shop):
    queue = await db_session.scalar(select(PrinterQueue).where(PrinterQueue.printer_id == shop["printer"].id))
    queue.is_paused = True
    shop["printer"].is_active = False
    shop["printer"].awaiting_plate_clear = True
    item = PrintQueueItem(queue_id=queue.id, position=1, status="pending")
    db_session.add(item)
    await db_session.flush()
    db_session.add_all([AutoQueueItem(status="pending"), AutoQueueItem(status="assigned", assigned_to_item_id=item.id)])
    await db_session.commit()
    emit, get, samples = capture()
    await production_metrics.queue_metrics(
        db_session, emit, SimpleNamespace(get_client=lambda _: None), datetime(2026, 11, 24)
    )
    assert get("pending_jobs", tier="auto") == get("pending_jobs", tier="printer") == 1
    for field in ("printer_maintenance", "printer_queue_paused", "printer_awaiting_plate_clear"):
        assert get(field, printer_id=str(shop["printer"].id)) == 1
    assert get("printer_telemetry_timestamp_known", printer_id=str(shop["printer"].id)) == 0
    assert not any(name == "printer_telemetry_age_seconds" for name, _ in samples)


async def test_metrics_auth_escaping_types_and_no_secret_output(async_client, db_session, printer_factory):
    await printer_factory(name='quoted " printer \\ line\nbreak')
    await async_client.put("/api/v1/settings/", json={"prometheus_enabled": True, "prometheus_token": "scrape-token"})
    denied = await async_client.get("/api/v1/metrics", headers={"Authorization": "Bearer wrong"})
    assert denied.status_code == 401
    response = await async_client.get("/api/v1/metrics", headers={"Authorization": "Bearer scrape-token"})
    assert response.status_code == 200, response.text
    assert "scrape-token" not in response.text
    families = list(text_string_to_metric_families(response.text))
    assert len({family.name for family in families}) == len(families)
    identities = [
        (sample.name, tuple(sorted(sample.labels.items()))) for family in families for sample in family.samples
    ]
    assert len(identities) == len(set(identities))
    for name in (
        "prints_total",
        "printer_prints_total",
        "filament_used_grams",
        "print_time_seconds",
        "stock_full_spools",
        "accounted_filament_window_grams",
        "print_output_window_known_prints",
        "print_loss_window_known_prints",
        "print_loss_window_prints",
        "print_loss_window_grams",
        "print_loss_window_cost",
    ):
        assert f"# TYPE bamdude_{name} gauge" in response.text
    assert format_labels(name='a"b\\c\nd') == '{name="a\\"b\\\\c\\nd"}'
    token = await db_session.scalar(select(Settings).where(Settings.key == "prometheus_token"))
    token.value = ""
    await db_session.commit()
    assert (await async_client.get("/api/v1/metrics")).status_code == 503


async def test_current_order_links_and_freshness_are_explicit(db_session, shop):
    linked, _ = await archive(db_session, shop, status="printing", quantities=(3, 1))
    linked.printer_id = shop["printer"].id
    unknown, _ = await archive(db_session, shop, status="printing", quantities=(3, 1))
    unknown.printer_id = shop["printer"].id
    unknown.project_id = unknown.project_line_id = None
    await db_session.commit()
    now = datetime(2026, 11, 24)
    client = SimpleNamespace(status_received_at=now.replace(tzinfo=timezone.utc).timestamp() - 12)
    emit, get, _ = capture()
    await production_metrics.queue_metrics(db_session, emit, SimpleNamespace(get_client=lambda _: client), now)
    assert (
        get(
            "running_order_archives",
            printer_id=str(shop["printer"].id),
            order_id=str(shop["order"]),
            line_id=str(shop["line"]),
        )
        == 1
    )
    assert get("running_order_archives", printer_id=str(shop["printer"].id), order_id="unknown", line_id="unknown") == 1
    assert get("printer_telemetry_age_seconds", printer_id=str(shop["printer"].id)) == 12


async def test_unknown_quality_is_valid_prometheus_nan(committing_client, db_session, shop):
    row, _ = await archive(db_session, shop, status="completed", quantities=(3, 1))
    await db_session.execute(delete(PrintArchivePart).where(PrintArchivePart.archive_id == row.id))
    await db_session.commit()
    await committing_client.put(
        "/api/v1/settings/", json={"prometheus_enabled": True, "prometheus_token": "scrape-token"}
    )
    response = await committing_client.get("/api/v1/metrics", headers={"Authorization": "Bearer scrape-token"})
    assert response.status_code == 200
    families = list(text_string_to_metric_families(response.text))
    defects = next(f for f in families if f.name == "bamdude_order_recorded_defective_pieces")
    assert math.isnan(defects.samples[0].value)


async def test_loss_windows_distinguish_defects_bookings_and_unbooked_estimates(db_session, shop):
    from backend.app.models.spoolman_usage_history import SpoolmanUsageHistory

    now = datetime(2026, 12, 24, 12)

    async def add(status, grams, cost, age=1, **fields):
        a, _ = await archive(db_session, shop, status=status, quantities=(2, 1))
        a.quantity = 3
        a.filament_used_grams = grams
        a.cost = cost
        a.completed_at = now - timedelta(hours=age)
        for key, value in fields.items():
            setattr(a, key, value)
        return a

    await add("completed", 30, 6, 24, defective_count=1, outcome_checked_at=None)
    await add("completed", 12, 0, defective_count=3, outcome_checked_at=now)
    await add("completed", 99, 20)
    failed = await add("failed", 11, 2, failure_reason=None, defective_count=3)
    stopped = await add("cancelled", 6, 1)
    spool = Spool(material="PETG", label_weight=1000)
    db_session.add(spool)
    await db_session.flush()
    for grams in (5, 6):
        db_session.add(SpoolUsageHistory(archive_id=failed.id, spool_id=spool.id, weight_used=grams))
    db_session.add(
        SpoolmanUsageHistory(
            archive_id=stopped.id, spoolman_spool_id=1, weight_used=6, source_token="past", created_at=now
        )
    )
    await add("aborted", 75, 15)
    await add("aborted", 0, 0, stopped_progress=0)
    await add("cancelled", 8, 2, stopped_progress=25)
    await add("cancelled", 0, 0, stopped_progress=1)
    await add("failed", 3, 1, printer_counted_grams=3)
    await add("cancelled", 0, 0, 250)
    await add("cancelled", 18, 4, 168)
    await add("failed", None, 6, 720)
    await add("failed", 99, 44, failure_reason="dispatchUploadFailed")
    await add("failed", 99, 44, is_calibration=True)
    await add("failed", 99, 44, deleted_at=now)
    await add("failed", 99, 44, extra_data={"dispatch_aborted": True})
    await add("failed", 99, 44, -1)
    await add("failed", 99, 44, 721)
    await add("printing", 99, 44)
    await add("completed", 9, None, 48, defective_count=2)
    await db_session.flush()
    emit, get, samples = capture()
    await production_metrics.print_loss_metrics(db_session, emit, now)
    assert len(samples) == 3 * 5 * 5

    def loss(reason, basis, window="24h"):
        labels = {"reason": reason, "basis": basis, "window": window}
        return (
            get("print_loss_window_prints", **labels),
            get("print_loss_window_grams", **labels),
            get("print_loss_window_cost", **labels),
            get("print_loss_window_known_prints", component="grams", **labels),
            get("print_loss_window_known_prints", component="cost", **labels),
        )

    assert loss("defect", "item_share") == (2, 22, 2, 2, 2)
    assert loss("failure", "recorded") == (3, 14, 3, 3, 3)
    assert loss("stopped", "recorded") == (3, 14, 3, 2, 3)
    assert loss("failure", "unverified") == (1, 75, 15, 1, 1)
    assert loss("stopped", "unverified") == (0, 0, 0, 0, 0)
    assert loss("stopped", "unverified", "7d") == (1, 18, 4, 1, 1)
    assert loss("defect", "item_share", "7d") == (3, 28, 2, 3, 2)
    assert loss("stopped", "unverified", "30d") == (2, 18, 4, 1, 2)
    assert loss("failure", "unverified", "30d") == (2, 75, 21, 1, 2)


async def test_output_and_loss_are_nan_when_no_plate_has_a_known_amount(db_session, shop):
    now = datetime(2026, 12, 24, 12)
    plate, _ = await archive(db_session, shop, status="completed", quantities=(2, 1))
    plate.completed_at = now
    plate.quantity = 3
    plate.defective_count = 1
    plate.outcome_checked_at = None
    plate.filament_used_grams = None
    plate.cost = None
    await db_session.flush()
    emit, get, _ = capture()
    await production_metrics.print_cost_metrics(db_session, emit, now)
    await production_metrics.print_loss_metrics(db_session, emit, now)
    output = {"window": "24h", "review": "unchecked"}
    assert get("print_output_window_prints", **output) == 1
    assert get("print_output_window_known_prints", **output) == 0
    assert math.isnan(get("print_output_window_estimated_grams", **output))
    loss = {"window": "24h", "reason": "defect", "basis": "item_share"}
    assert get("print_loss_window_prints", **loss) == 1
    for component in ("grams", "cost"):
        assert get("print_loss_window_known_prints", component=component, **loss) == 0
        assert math.isnan(get(f"print_loss_window_{component}", **loss))
