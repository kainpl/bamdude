"""Prometheus metrics endpoint for external monitoring."""

import hmac
import math
import platform

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import APP_VERSION
from backend.app.core.database import get_db
from backend.app.models.archive import PrintArchive
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.models.settings import Settings
from backend.app.services import archive_listing, db_health
from backend.app.services.printer_manager import printer_manager, supports_chamber_temp

router = APIRouter(tags=["metrics"])


async def get_prometheus_settings(db: AsyncSession) -> tuple[bool, str]:
    """Get Prometheus settings from database."""
    result = await db.execute(select(Settings).where(Settings.key.in_(["prometheus_enabled", "prometheus_token"])))
    settings_dict = {s.key: s.value for s in result.scalars().all()}

    enabled = settings_dict.get("prometheus_enabled", "false").lower() == "true"
    token = settings_dict.get("prometheus_token", "")
    return enabled, token


def format_labels(**labels: str) -> str:
    """Format label key-value pairs for Prometheus."""
    if not labels:
        return ""

    def escape(value):
        return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')

    pairs = [f'{k}="{escape(v)}"' for k, v in labels.items() if v is not None]
    return "{" + ",".join(pairs) + "}"


def state_to_numeric(state: str) -> int:
    """Convert printer state string to numeric value."""
    state_map = {
        "unknown": 0,
        "IDLE": 1,
        "RUNNING": 2,
        "PAUSE": 3,
        "FINISH": 4,
        "FAILED": 5,
        "PREPARE": 6,
        "SLICING": 7,
    }
    return state_map.get(state, 0)


@router.get("/metrics", response_class=Response)
async def get_metrics(
    db: AsyncSession = Depends(get_db),
    authorization: str | None = Header(None),
):
    """
    Prometheus metrics endpoint.

    Returns metrics in Prometheus text exposition format.
    Requires prometheus_enabled setting to be true.
    Requires a configured prometheus_token and Bearer token authentication.
    """
    # Check if enabled
    enabled, token = await get_prometheus_settings(db)

    if not enabled:
        raise HTTPException(status_code=404, detail="Prometheus metrics not enabled")

    # Settings already refuse enabling an unprotected exporter. Legacy imports
    # or hand-edited databases must not expose production/stock data either.
    if not token.strip():
        raise HTTPException(status_code=503, detail="Configure a Prometheus token before scraping metrics")

    # Check authentication if token is set
    if token:
        if not authorization:
            raise HTTPException(status_code=401, detail="Authorization required")
        if not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Bearer token required")
        provided_token = authorization[7:]  # Remove "Bearer " prefix
        if not hmac.compare_digest(provided_token.encode(), token.encode()):
            raise HTTPException(status_code=401, detail="Invalid token")

    lines: list[str] = []

    # =========================================================================
    # Build info
    # =========================================================================

    lines.append("# HELP bamdude_build_info Build and version information")
    lines.append("# TYPE bamdude_build_info gauge")
    build_labels = format_labels(
        version=APP_VERSION,
        python_version=platform.python_version(),
        platform=platform.system(),
        architecture=platform.machine(),
    )
    lines.append(f"bamdude_build_info{build_labels} 1")

    # =========================================================================
    # Printer metrics
    # =========================================================================

    # Get all printers from DB
    result = await db.execute(select(Printer).where(Printer.is_active == True).where(Printer.archived.is_(False)))  # noqa: E712
    printers = list(result.scalars().all())

    # Build lookup for printer info
    printer_info = {p.id: p for p in printers}

    # Get all connected printer statuses
    all_statuses = printer_manager.get_all_statuses()

    # Printer connection status
    lines.append("# HELP bamdude_printer_connected Printer connection status (1=connected, 0=disconnected)")
    lines.append("# TYPE bamdude_printer_connected gauge")
    for printer in printers:
        status = all_statuses.get(printer.id)
        connected = 1 if status and status.connected else 0
        labels = format_labels(
            printer_id=str(printer.id),
            printer_name=printer.name,
            serial=printer.serial_number,
            model=printer.model or "unknown",
        )
        lines.append(f"bamdude_printer_connected{labels} {connected}")

    # Printer state
    lines.append("")
    lines.append(
        "# HELP bamdude_printer_state Printer state (0=unknown, 1=idle, 2=running, 3=pause, 4=finish, 5=failed, 6=prepare, 7=slicing)"
    )
    lines.append("# TYPE bamdude_printer_state gauge")
    for printer in printers:
        status = all_statuses.get(printer.id)
        state_val = state_to_numeric(status.state) if status else 0
        labels = format_labels(
            printer_id=str(printer.id),
            printer_name=printer.name,
            serial=printer.serial_number,
        )
        lines.append(f"bamdude_printer_state{labels} {state_val}")

    # Print progress
    lines.append("")
    lines.append("# HELP bamdude_print_progress Current print progress (0-100)")
    lines.append("# TYPE bamdude_print_progress gauge")
    for printer in printers:
        status = all_statuses.get(printer.id)
        progress = status.progress if status else 0
        labels = format_labels(
            printer_id=str(printer.id),
            printer_name=printer.name,
            serial=printer.serial_number,
        )
        lines.append(f"bamdude_print_progress{labels} {progress:.1f}")

    # Remaining time
    lines.append("")
    lines.append("# HELP bamdude_print_remaining_seconds Estimated remaining print time in seconds")
    lines.append("# TYPE bamdude_print_remaining_seconds gauge")
    for printer in printers:
        status = all_statuses.get(printer.id)
        remaining = status.remaining_time * 60 if status else 0  # Convert minutes to seconds
        labels = format_labels(
            printer_id=str(printer.id),
            printer_name=printer.name,
            serial=printer.serial_number,
        )
        lines.append(f"bamdude_print_remaining_seconds{labels} {remaining}")

    # Layer progress
    lines.append("")
    from backend.app.services.layer_projection import resolve_layer_pair

    layer_pairs = {p.id: resolve_layer_pair(printer_manager, p.id, all_statuses.get(p.id)) for p in printers}
    lines.append("# HELP bamdude_print_layer_current Current layer number")
    lines.append("# TYPE bamdude_print_layer_current gauge")
    for printer in printers:
        status = all_statuses.get(printer.id)
        layer = layer_pairs[printer.id].layer_num
        labels = format_labels(
            printer_id=str(printer.id),
            printer_name=printer.name,
            serial=printer.serial_number,
        )
        lines.append(f"bamdude_print_layer_current{labels} {layer}")

    lines.append("")
    lines.append("# HELP bamdude_print_layer_total Total layers in current print")
    lines.append("# TYPE bamdude_print_layer_total gauge")
    for printer in printers:
        status = all_statuses.get(printer.id)
        total = layer_pairs[printer.id].total_layers
        labels = format_labels(
            printer_id=str(printer.id),
            printer_name=printer.name,
            serial=printer.serial_number,
        )
        lines.append(f"bamdude_print_layer_total{labels} {total}")

    # =========================================================================
    # Temperature metrics
    # =========================================================================

    lines.append("")
    lines.append("# HELP bamdude_bed_temp_celsius Current bed temperature")
    lines.append("# TYPE bamdude_bed_temp_celsius gauge")
    for printer in printers:
        status = all_statuses.get(printer.id)
        temp = status.temperatures.get("bed", 0) if status else 0
        labels = format_labels(
            printer_id=str(printer.id),
            printer_name=printer.name,
            serial=printer.serial_number,
        )
        lines.append(f"bamdude_bed_temp_celsius{labels} {temp:.1f}")

    lines.append("")
    lines.append("# HELP bamdude_bed_target_celsius Target bed temperature")
    lines.append("# TYPE bamdude_bed_target_celsius gauge")
    for printer in printers:
        status = all_statuses.get(printer.id)
        temp = status.temperatures.get("bed_target", 0) if status else 0
        labels = format_labels(
            printer_id=str(printer.id),
            printer_name=printer.name,
            serial=printer.serial_number,
        )
        lines.append(f"bamdude_bed_target_celsius{labels} {temp:.1f}")

    lines.append("")
    lines.append("# HELP bamdude_nozzle_temp_celsius Current nozzle temperature")
    lines.append("# TYPE bamdude_nozzle_temp_celsius gauge")
    for printer in printers:
        status = all_statuses.get(printer.id)
        # Primary nozzle
        temp = status.temperatures.get("nozzle", 0) if status else 0
        labels = format_labels(
            printer_id=str(printer.id),
            printer_name=printer.name,
            serial=printer.serial_number,
            nozzle="0",
        )
        lines.append(f"bamdude_nozzle_temp_celsius{labels} {temp:.1f}")
        # Second nozzle if present
        if status and "nozzle_2" in status.temperatures:
            temp2 = status.temperatures.get("nozzle_2", 0)
            labels2 = format_labels(
                printer_id=str(printer.id),
                printer_name=printer.name,
                serial=printer.serial_number,
                nozzle="1",
            )
            lines.append(f"bamdude_nozzle_temp_celsius{labels2} {temp2:.1f}")

    lines.append("")
    lines.append("# HELP bamdude_nozzle_target_celsius Target nozzle temperature")
    lines.append("# TYPE bamdude_nozzle_target_celsius gauge")
    for printer in printers:
        status = all_statuses.get(printer.id)
        temp = status.temperatures.get("nozzle_target", 0) if status else 0
        labels = format_labels(
            printer_id=str(printer.id),
            printer_name=printer.name,
            serial=printer.serial_number,
            nozzle="0",
        )
        lines.append(f"bamdude_nozzle_target_celsius{labels} {temp:.1f}")
        if status and "nozzle_2_target" in status.temperatures:
            temp2 = status.temperatures.get("nozzle_2_target", 0)
            labels2 = format_labels(
                printer_id=str(printer.id),
                printer_name=printer.name,
                serial=printer.serial_number,
                nozzle="1",
            )
            lines.append(f"bamdude_nozzle_target_celsius{labels2} {temp2:.1f}")

    lines.append("")
    lines.append(
        "# HELP bamdude_chamber_temp_celsius Current chamber temperature (only for models with chamber sensor)"
    )
    lines.append("# TYPE bamdude_chamber_temp_celsius gauge")
    for printer in printers:
        # Only report chamber temp for models that have a real sensor
        if not supports_chamber_temp(printer.model):
            continue
        status = all_statuses.get(printer.id)
        temp = status.temperatures.get("chamber", 0) if status else 0
        labels = format_labels(
            printer_id=str(printer.id),
            printer_name=printer.name,
            serial=printer.serial_number,
        )
        lines.append(f"bamdude_chamber_temp_celsius{labels} {temp:.1f}")

    # =========================================================================
    # Fan speeds
    # =========================================================================

    lines.append("")
    lines.append("# HELP bamdude_fan_speed_percent Fan speed percentage")
    lines.append("# TYPE bamdude_fan_speed_percent gauge")
    for printer in printers:
        status = all_statuses.get(printer.id)
        if not status:
            continue
        # These read ``status.temperatures["part_fan"|"aux_fan"|"chamber_fan"]``,
        # keys that **nothing in the backend has ever written** — the fan speeds
        # live in their own fields on PrinterState, already converted to percent
        # by ``parse_fan_speed``. So this series emitted its HELP/TYPE header and
        # never a single sample, and a Grafana alert built on it sat silently
        # false forever. An always-empty metric is worse than a missing one: the
        # metric exists, the query returns no data, and "no data" reads as
        # "no problem".
        #
        # Not covered here: the second auxiliary fan on P2S / X2D, which exists
        # only inside ``airduct_parts`` and has no flat field. Exporting it is a
        # new series, not this fix.
        for fan_label, value in (
            ("part", status.cooling_fan_speed),
            ("aux", status.big_fan1_speed),
            ("chamber", status.big_fan2_speed),
        ):
            if value is None:
                continue
            labels = format_labels(
                printer_id=str(printer.id),
                printer_name=printer.name,
                serial=printer.serial_number,
                fan=fan_label,
            )
            lines.append(f"bamdude_fan_speed_percent{labels} {value:.1f}")

    # =========================================================================
    # WiFi signal
    # =========================================================================

    lines.append("")
    lines.append("# HELP bamdude_wifi_signal_dbm WiFi signal strength in dBm")
    lines.append("# TYPE bamdude_wifi_signal_dbm gauge")
    for printer in printers:
        status = all_statuses.get(printer.id)
        if status and status.wifi_signal is not None:
            labels = format_labels(
                printer_id=str(printer.id),
                printer_name=printer.name,
                serial=printer.serial_number,
            )
            lines.append(f"bamdude_wifi_signal_dbm{labels} {status.wifi_signal}")

    # =========================================================================
    # Print statistics (from database)
    # =========================================================================

    # Total prints by status
    lines.append("")
    lines.append(
        "# HELP bamdude_prints_total Current archive row count by result; mutable snapshot, not an event counter"
    )
    lines.append("# TYPE bamdude_prints_total gauge")
    # A calibration print's row is not an archive entry (``archive_listing``): no metric counts it.
    listed = archive_listing.listed_archive_clause()
    result = await db.execute(
        select(PrintArchive.status, func.count(PrintArchive.id)).where(listed).group_by(PrintArchive.status)
    )
    for print_result, count in result.all():
        result_label = print_result or "unknown"
        labels = format_labels(result=result_label)
        lines.append(f"bamdude_prints_total{labels} {count}")

    # Total prints per printer
    lines.append("")
    lines.append("# HELP bamdude_printer_prints_total Total prints per printer")
    lines.append("# TYPE bamdude_printer_prints_total gauge")
    result = await db.execute(
        select(PrintArchive.printer_id, func.count(PrintArchive.id)).where(listed).group_by(PrintArchive.printer_id)
    )
    for printer_id, count in result.all():
        if printer_id and printer_id in printer_info:
            p = printer_info[printer_id]
            labels = format_labels(
                printer_id=str(printer_id),
                printer_name=p.name,
                serial=p.serial_number,
            )
            lines.append(f"bamdude_printer_prints_total{labels} {count}")

    # Total filament used - filament_used_grams already contains the total for each print job
    lines.append("")
    lines.append(
        "# HELP bamdude_filament_used_grams Legacy raw archive grams, includes estimates; use accounted_filament_window_grams for booked consumption"
    )
    lines.append("# TYPE bamdude_filament_used_grams gauge")
    result = await db.execute(select(func.coalesce(func.sum(PrintArchive.filament_used_grams), 0)).where(listed))
    total_filament = result.scalar() or 0
    lines.append(f"bamdude_filament_used_grams {total_filament:.1f}")

    # Total print time
    lines.append("")
    lines.append(
        "# HELP bamdude_print_time_seconds Raw archive time snapshot, includes estimates; not an elapsed-time counter"
    )
    lines.append("# TYPE bamdude_print_time_seconds gauge")
    result = await db.execute(select(func.coalesce(func.sum(PrintArchive.print_time_seconds), 0)).where(listed))
    total_time = result.scalar() or 0
    lines.append(f"bamdude_print_time_seconds {total_time}")

    # =========================================================================
    # Queue metrics
    # =========================================================================

    lines.append("")
    lines.append("# HELP bamdude_queue_pending Number of pending queue items")
    lines.append("# TYPE bamdude_queue_pending gauge")
    result = await db.execute(select(func.count(PrintQueueItem.id)).where(PrintQueueItem.status == "pending"))
    pending_count = result.scalar() or 0
    lines.append(f"bamdude_queue_pending {pending_count}")

    lines.append("")
    lines.append("# HELP bamdude_queue_printing Number of currently printing queue items")
    lines.append("# TYPE bamdude_queue_printing gauge")
    result = await db.execute(select(func.count(PrintQueueItem.id)).where(PrintQueueItem.status == "printing"))
    printing_count = result.scalar() or 0
    lines.append(f"bamdude_queue_printing {printing_count}")

    # =========================================================================
    # System metrics
    # =========================================================================

    lines.append("")
    lines.append("# HELP bamdude_printers_connected Number of connected printers")
    lines.append("# TYPE bamdude_printers_connected gauge")
    connected_count = sum(1 for s in all_statuses.values() if s.connected)
    lines.append(f"bamdude_printers_connected {connected_count}")

    lines.append("")
    lines.append("# HELP bamdude_printers_total Total number of configured printers")
    lines.append("# TYPE bamdude_printers_total gauge")
    lines.append(f"bamdude_printers_total {len(printers)}")

    # --- database ------------------------------------------------------------
    # ⚠️ Only the cheap probes. A scrape can run every 15 seconds, so
    # pg_stat_database (one row) is in and per-table sizes (a walk of
    # pg_total_relation_size over every relation) are deliberately not.
    #
    # A probe that failed emits NO line rather than a zero: a gap in a time
    # series is honest, a fabricated 0 is not.
    try:
        health = await db_health.collect(db)
    except Exception:  # noqa: BLE001 — metrics never take the endpoint down
        health = None

    if health:
        lines.append("")
        lines.append("# HELP bamdude_db_info Database backend information")
        lines.append("# TYPE bamdude_db_info gauge")
        lines.append(
            "bamdude_db_info"
            + format_labels(
                engine=health["engine"],
                version=health.get("version") or "unknown",
                mode=health["mode"],
            )
            + " 1"
        )

        if health.get("size_bytes") is not None:
            lines.append("")
            lines.append("# HELP bamdude_db_size_bytes Size of the database on disk")
            lines.append("# TYPE bamdude_db_size_bytes gauge")
            lines.append(f"bamdude_db_size_bytes {health['size_bytes']}")

        pool = health.get("pool") or {}
        for metric, key, helptext in (
            ("bamdude_db_pool_size", "current_size", "Connections currently held by the pool"),
            ("bamdude_db_pool_checked_out", "checked_out", "Connections checked out of the pool"),
            ("bamdude_db_pool_overflow", "overflow", "Connections opened beyond pool_size"),
        ):
            if pool.get(key) is not None:
                lines.append("")
                lines.append(f"# HELP {metric} {helptext}")
                lines.append(f"# TYPE {metric} gauge")
                lines.append(f"{metric} {pool[key]}")

        pg = health.get("postgres")
        if pg:
            if pg.get("cache_hit_ratio") is not None:
                lines.append("")
                lines.append("# HELP bamdude_db_cache_hit_ratio Shared-buffer hit ratio (0-1)")
                lines.append("# TYPE bamdude_db_cache_hit_ratio gauge")
                lines.append(f"bamdude_db_cache_hit_ratio {pg['cache_hit_ratio']}")
            lines.append("")
            lines.append("# HELP bamdude_db_connections Backends currently connected")
            lines.append("# TYPE bamdude_db_connections gauge")
            lines.append(f"bamdude_db_connections {pg['connections']['used']}")
            lines.append("")
            lines.append("# HELP bamdude_db_deadlocks_total Deadlocks detected in this database")
            lines.append("# TYPE bamdude_db_deadlocks_total counter")
            lines.append(f"bamdude_db_deadlocks_total {pg['deadlocks']}")

        sqlite = health.get("sqlite")
        if sqlite:
            if sqlite.get("wal_bytes") is not None:
                lines.append("")
                lines.append("# HELP bamdude_db_wal_bytes Size of the SQLite write-ahead log")
                lines.append("# TYPE bamdude_db_wal_bytes gauge")
                lines.append(f"bamdude_db_wal_bytes {sqlite['wal_bytes']}")
            if sqlite.get("freelist_count") is not None:
                lines.append("")
                lines.append("# HELP bamdude_db_freelist_pages Free pages inside the SQLite file")
                lines.append("# TYPE bamdude_db_freelist_pages gauge")
                lines.append(f"bamdude_db_freelist_pages {sqlite['freelist_count']}")

    from backend.app.services.production_metrics import collect_production_metrics

    families = {}

    def emit(name, help_text, value, **labels):
        name = "bamdude_" + name
        if name not in families:
            families[name] = ["", f"# HELP {name} {help_text}", f"# TYPE {name} gauge"]
        sample = "NaN" if isinstance(value, float) and math.isnan(value) else str(value)
        families[name].append(f"{name}{format_labels(**labels)} {sample}")

    await collect_production_metrics(db, emit, printer_manager)
    for samples in families.values():
        lines.extend(samples)

    # Add trailing newline
    lines.append("")

    content = "\n".join(lines)
    return Response(content=content, media_type="text/plain; version=0.0.4; charset=utf-8")
