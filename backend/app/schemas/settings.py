import json
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, BaseModel, Field, StrictBool, ValidationInfo, field_validator

from backend.app.core.timezones import server_timezone
from backend.app.mcp_server.config import McpConfig, canonical_endpoint


def _operator_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("Unknown operator forecast timezone") from exc
    return value


OperatorTimezone = Annotated[str, AfterValidator(_operator_timezone)]


def storable_text(value: str) -> bool:
    """Whether a ``settings`` row can hold this text on every backend (C047 acceptance A16).

    SQLite refuses an unpaired surrogate at the write and PostgreSQL a NUL character as well.
    Refused only there, a save fails after it has decided what it changes -- a change of the
    Spoolman source after the overlay is forgotten and the generation raised -- so every door
    that writes a setting refuses such text before anything is decided, on both backends alike.
    """
    if "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


OPERATOR_TIME_PATTERN = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"

# Outbound service URLs validated when they are saved, so a bad value is rejected
# at configuration time with a message naming the field rather than failing
# opaquely at request time. All of these are commonly self-hosted on the same
# host or LAN as BamDude, so the LAN-service policy applies — see
# ``api/routes/_url_safety.assert_safe_lan_service_url``.
#
# Module-level rather than a class attribute so the drift-guard test can import
# the real tuple and cannot fall out of step with it. **Any new outbound-URL
# setting belongs here** — or, if it must be reachable on the public internet, on
# the stricter OIDC guard instead.
LAN_SERVICE_URL_SETTINGS = ("ha_url", "obico_ml_url", "orcaslicer_api_url", "bambu_studio_api_url")
SERVICE_CREDENTIAL_URL_FIELDS = frozenset({"ha_url", "obico_ml_url", "ldap_server_url"})
#: A numeric Home Assistant entity, or empty. The id goes into a request path, so its shape is closed.
ENERGY_PRICE_ENTITY_PATTERN = r"^$|^(sensor|input_number|number)\.[a-z0-9_]+$"


def opaque_service_url(value: str | None) -> bool:
    """Legacy base URLs may themselves carry credentials; never echo them."""
    if not value:
        return False
    try:
        parsed = urlsplit(value)
        return bool(
            not parsed.scheme
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.port is not None
            and not 1 <= parsed.port <= 65535
            or any(char.isspace() for char in value)
        )
    except ValueError:
        return True


# ⚠️ ``docker_compose_dir`` is unusual among the string settings: BamDude never
# consumes it. It is interpolated into a shell command that the Settings page
# invites the operator to copy and paste into a root-capable terminal. A value
# like ``/opt/bamdude; rm -rf /`` would render as a perfectly plausible-looking
# update command, so anyone holding ``settings:update`` could hand every admin a
# destructive one-liner to run. Restricting it to characters that occur in real
# paths removes that entirely.
_COMPOSE_DIR_ALLOWED = re.compile(r"^[\w \-./\\:~]+$")
_COMPOSE_DIR_MAX_LEN = 512


class AppSettings(BaseModel):
    """Application settings schema."""

    mcp_enabled: bool = False
    mcp_allow_http: bool = False
    mcp_endpoint_url: str = ""
    mcp_allowed_hosts: list[str] = Field(default_factory=list)
    mcp_allowed_origins: list[str] = Field(default_factory=list)

    save_thumbnails: bool = Field(default=True, description="Extract and save preview images from 3MF files")
    capture_finish_photo: bool = Field(
        default=False,
        description=(
            "Capture finish photos and notification images. BamDude may capture frames "
            "in the background while printing to preserve the last view of the print; "
            "this does not enable the printer's timelapse."
        ),
    )
    # The chamber light for the camera (services/camera_light). Off by
    # default and the printer's own camera_light_auto can override either way;
    # Obico is a separate yes because it polls the camera for the whole print.
    camera_light_auto: bool = Field(
        default=False,
        description=(
            "Switch the chamber light on for the camera when it is off, and back off afterwards. "
            "Only a light BamDude switched on is switched off again."
        ),
    )
    camera_light_auto_obico: bool = Field(
        default=False,
        description="Also switch the light on for Obico's failure-detection frames (the whole print).",
    )
    # ⚠️ Off by default, and it stays off unless somebody chooses it. "BamDude
    # has a copy" is not the same as "nobody needs it on the machine" — the
    # recording may be there to watch from the printer's own screen or to carry
    # away on the card.
    delete_timelapse_after_attach: bool = Field(
        default=False,
        description=(
            "Delete a timelapse from the printer once it has been attached to its archive. "
            "Only ever after a successful attach, and through the medium it was read from."
        ),
    )
    archive_3mf_retention_enabled: bool = Field(
        default=False,
        description="Auto-delete 3MF files of archive groups whose newest print is older than the retention window",
    )
    archive_3mf_retention_days: int = Field(
        default=30,
        ge=1,
        description="Days since the design's most recent print before its 3MF copies are eligible for cleanup. Minimum 1.",
    )
    # Runout zero-point accounting (usage journal, m153).
    runout_zero_point_enabled: bool = Field(
        default=True,
        description="Close a spool at exactly empty when the printer reports an unambiguous filament runout",
    )
    runout_archive_spool_enabled: bool = Field(
        default=False,
        description=(
            "After the runout zero-point closes a spool at empty, also archive it – only when the "
            "runout episode was closed by an AMS auto-switch or a replacement loaded into the slot"
        ),
    )
    ams_sync_bidirectional: bool = Field(
        default=True,
        description=(
            "Allow idle AMS readings to correct a Bambu-tagged spool's weight downward "
            "(a value must repeat across two reports a minute apart)"
        ),
    )
    runout_purge_grams: int = Field(
        default=0,
        ge=0,
        le=500,
        description="Grams charged to the backup spool for the purge of an AMS auto-switch (0 = off)",
    )
    usage_events_retention_hours: int = Field(
        default=72,
        ge=1,
        le=8760,
        description="Hours to keep a finished print's usage-journal events (runout/tray timeline) for forensics",
    )
    # 0 = unset. There is no sensible default price of plastic, and a
    # plausible figure reads as an answer while a blank reads as a blank.
    default_filament_cost: float = Field(default=0.0, description="Default filament cost per kg (0 = unset)")
    currency: str = Field(default="USD", description="Currency for cost tracking")
    energy_cost_per_kwh: float = Field(default=0.15, description="Electricity cost per kWh for energy tracking")
    # Where the price comes from (m245). With "homeassistant" the sensor is read hourly and
    # energy_cost_per_kwh holds the last price read; services/energy_price.py owns both.
    energy_price_source: Literal["fixed", "homeassistant"] = Field(
        default="fixed", description="Electricity price source: a fixed price or a Home Assistant sensor"
    )
    energy_price_ha_entity: str = Field(
        default="",
        max_length=255,
        pattern=ENERGY_PRICE_ENTITY_PATTERN,
        description="Home Assistant entity that reports the electricity price",
    )
    # Dispatch notes (spec workshop-dispatch-notes, rule 10) — copied into each new note.
    document_supplier_name: str = Field(default="", max_length=255, description="Supplier name on dispatch notes")
    document_supplier_address: str = Field(default="", max_length=255, description="Supplier address")
    document_supplier_phone: str = Field(default="", max_length=255, description="Supplier phone")
    document_supplier_code: str = Field(default="", max_length=255, description="Supplier company / tax code")
    document_supplier_iban: str = Field(default="", max_length=255, description="Supplier IBAN")

    # Spoolman integration
    spoolman_enabled: bool = Field(default=False, description="Enable Spoolman integration for filament tracking")

    # Zigbee coordinator (phase 1). Declared here rather than left as loose
    # key-value rows because ``update_settings`` persists exactly the fields
    # this schema declares — an undeclared key is silently dropped by Pydantic,
    # so without these there is no way to configure Zigbee short of writing to
    # the database by hand. The phase-4 UI binds to the same three.
    zigbee_enabled: bool = Field(default=False, description="Run the built-in Zigbee coordinator")
    # Off by default: a farm with no label printer must not be shown a queue
    # nothing will ever drain.
    device_labels_enabled: bool = Field(
        default=False,
        description="Print spool and order labels directly on label printers: a Brother QL on the network "
        "or a printer attached to a desktop bridge",
    )
    # On by default: a reset asks first and takes an optional comment. Off, the Maintenance
    # page resets at once and the history entry has no comment.
    maintenance_confirm_reset: bool = Field(
        default=True,
        description="Ask for confirmation (and an optional comment) before a maintenance task is reset",
    )
    # Off by default: the downtime journal and the spare-parts catalog are a module a farm
    # opts into; off, the maintenance it had is all it sees.
    extended_maintenance_enabled: bool = Field(
        default=False,
        description="Keep a downtime journal and a spare-parts catalog (Extended maintenance)",
    )
    zigbee_transport: str = Field(default="ethernet", description="Zigbee dongle transport: ethernet or usb")
    zigbee_path: str = Field(
        default="",
        description="Zigbee dongle address: host:port for ethernet, serial device path for usb",
    )
    spoolman_url: str = Field(default="", description="Spoolman server URL (e.g., http://localhost:7912)")
    spoolman_sync_mode: str = Field(
        default="auto", description="Sync mode: 'auto' syncs immediately, 'manual' requires button press"
    )
    spoolman_disable_weight_sync: bool = Field(
        default=False,
        description="Disable remaining_weight sync. When enabled, only location is updated for existing spools.",
    )
    spoolman_report_partial_usage: bool = Field(
        default=True,
        description="Report Partial Usage for Failed Prints. When a print fails or is cancelled, report the estimated filament used up to that point based on layer progress.",
    )
    auto_add_unknown_rfid: bool = Field(
        default=True,
        description="Automatically add spools with unknown RFID tags to inventory. Disable if you pre-create inventory entries manually to avoid duplicates.",
    )
    disable_filament_warnings: bool = Field(
        default=False,
        description="Disable insufficient filament warnings when printing or queueing prints",
    )

    # Virtual spool display name — composed per-request on the frontend from the
    # Spool's columns + computed fields. Available placeholders: {brand},
    # {material}, {subtype}, {color_name}, {slicer_filament_name}, {note},
    # {label_weight_g}, {label_weight_kg}, {remaining_g}, {remaining_kg},
    # {remaining_pct}, {color_hex}, {cost_per_kg}. Unknown placeholders are
    # kept verbatim so typos surface instead of silently collapsing. Used by
    # the Filaments page for tokenised substring search and sort-by-name.
    spool_display_template: str = Field(
        default="{brand} {material} {subtype} {color_name}",
        description="Template for the synthesised spool display name",
    )

    # The operator's spool order: comma-separated ``<field>_asc|_desc`` levels
    # (fields: inventory_service.SPOOL_ORDER_KEYS). Orders the slot-assignment
    # picker, and the Filaments list while no column is chosen. Empty = each
    # list's built-in order.
    spool_sort_order: str = Field(default="", description="Default order of spool lists, as sort levels")

    # Updates
    check_updates: bool = Field(default=True, description="Automatically check for updates on startup")
    check_printer_firmware: bool = Field(default=True, description="Check for printer firmware updates from Bambu Lab")
    include_beta_updates: bool = Field(default=False, description="Include beta/prerelease versions in update checks")
    telemetry_enabled: bool = Field(
        default=True, description="Send anonymized usage telemetry (opt-out; no PII, no IPs, no serials)"
    )

    # Language
    language: str = Field(default="en", description="UI language (en, de, fr, ja, it, pt-BR)")

    # Telegram
    telegram_registration_open: bool = Field(
        default=False, description="Allow unknown Telegram chats to auto-register (pending admin activation)"
    )

    # Bed cooled notification threshold
    bed_cooled_threshold: float = Field(
        default=35.0, description="Bed temperature threshold for cooled notification (°C)"
    )

    # Heads-up before a pause the slicer put into the print (the ``pause_coming_up`` event)
    pause_warning_minutes: int = Field(
        default=5,
        ge=0,
        le=120,
        description="Minutes before a slicer pause at which the pause-coming-up event fires; 0 = never",
    )

    # How long a completed print may stay unchecked before its one reminder (the
    # ``print_outcome_unchecked`` event). 5 minutes to a week.
    outcome_reminder_after_minutes: int = Field(
        default=60,
        ge=5,
        le=10080,
        description="Minutes a completed print may stay unchecked before the result-not-checked reminder is sent",
    )

    # AMS threshold settings for humidity and temperature coloring
    ams_humidity_good: int = Field(default=40, description="Humidity threshold for good (green): <= this value")
    ams_humidity_fair: int = Field(
        default=60, description="Humidity threshold for fair (orange): <= this value, > is red"
    )
    ams_temp_good: float = Field(default=28.0, description="Temperature threshold for good (blue): <= this value")
    ams_temp_fair: float = Field(
        default=35.0, description="Temperature threshold for fair (orange): <= this value, > is red"
    )
    # Separate from ams_temp_fair on purpose (upstream #2905): the fair band
    # decides when the AMS card turns amber, this decides when a notification is
    # sent. 35 °C is a sensible place to change a colour and not to page someone.
    # None = not set → falls back to ams_temp_fair, so existing installs keep
    # behaving exactly as before.
    ams_temp_alarm: float | None = Field(
        default=None,
        description="Temperature threshold (°C) for sending an AMS alarm. Unset falls back to ams_temp_fair.",
    )
    ams_history_retention_days: int = Field(default=30, description="Number of days to keep AMS sensor history data")
    inbox_retention_days: int = Field(
        default=30, ge=1, le=365, description="Number of days to keep in-app inbox notifications"
    )
    plug_power_history_retention_days: int = Field(
        default=30, description="Number of days to keep smart-plug power history"
    )
    sensor_history_retention_days: int = Field(
        default=30, description="Number of days to keep sensor measurement history"
    )
    plug_power_sample_seconds: int = Field(
        default=60, description="How often plugs that do not report on their own are read for history"
    )
    # The stalled-plug inbox warning repeats this often while its episode stays open; 0 = once per episode.
    plug_stall_reminder_hours: int = Field(
        default=24,
        ge=0,
        le=720,
        description="Hours between repeated warnings about a plug whose energy counter stays stalled; 0 = warn once",
    )
    printer_sensor_history_retention_days: int = Field(
        default=30, description="Number of days to keep printer heater (nozzle/bed/chamber) history data"
    )
    log_retention_days: int = Field(
        default=7,
        ge=1,
        le=365,
        description="Number of days to keep historical daily log archives (bamdude-YYYY-MM-DD.log).",
    )
    slow_query_ms: int = Field(
        default=0,
        ge=0,
        le=60000,
        description="Log a warning for any SQL statement slower than this, in milliseconds. 0 disables.",
    )
    slow_request_ms: int = Field(
        default=0,
        ge=0,
        le=600000,
        description="Log a warning for any HTTP request slower than this, in milliseconds. 0 disables.",
    )

    # Queue auto-drying settings
    queue_drying_enabled: bool = Field(
        default=False, description="Automatically dry AMS filament between queued prints"
    )
    prefer_lowest_filament: bool = Field(
        default=True,
        description="When multiple AMS trays match, prefer the one with lowest remaining filament",
    )
    queue_shortest_first: bool = Field(
        default=False,
        description="Auto-queue: prefer shorter print jobs first (with been_jumped starvation guard)",
    )
    queue_loaded_filament_first: bool = Field(
        default=False,
        description="Printer queues: a job whose filament is not loaded, or whose spool is too short, waits and the "
        "jobs behind it that fit run first (upstream #3587)",
    )
    queue_max_wait_hours: int | None = Field(
        default=48,
        ge=1,
        le=8760,
        description="Loaded filament first: after this many hours a waiting job has priority and its queue holds "
        "for it again; null = no limit",
    )
    queue_reread_unidentified_spools: bool = Field(
        default=False,
        description="Before a queued job starts, have the AMS read the spools it holds but has not read, such as "
        "ones loaded during a print (upstream #3131)",
    )
    filament_override_inventory: bool = Field(
        default=False,
        description="AutoQueue's filament override offers the built-in inventory's colours with their stock, and a "
        "job waiting for a filament the inventory has none of says so (upstream #3590). Farm-wide, off by default",
    )
    queue_group_batches: bool = Field(
        default=True,
        description="Queues: show a batch's copies standing together as one group that moves whole; "
        "off, every copy is its own row and moves alone",
    )
    auto_queue_rebalance_models: bool = Field(
        default=False,
        description="Auto-queue: move an order line's pending prints to idle printers of another model when that finishes sooner",
    )
    auto_queue_return_failed: bool = Field(
        default=False, description="Automatically return proven failed AutoQueue jobs"
    )
    auto_queue_compatible_models: bool = Field(
        default=False,
        description="Auto-queue: use Bambu Studio compatible printer models when no exact model is ready",
    )
    model_dispatch_order: Literal["fewest_hours", "most_hours", "least_recently_used", "priority"] = Field(
        default="fewest_hours",
        description=(
            "Which printer an AutoQueue job takes among printers equally fit for it (upstream #2915): the fewest "
            "print hours, the most, the one idle the longest, or the printers' own priority"
        ),
    )
    default_force_color_match: bool = Field(
        default=False,
        description="Default exact colour matching for new order-plan jobs and the print dialog",
    )
    auto_order_for_batches: bool = Field(
        default=True,
        description="Print dialog: a submission of two or more prints proposes a new order for the batch (spec 2026-09-06, Decision 6)",
    )
    # Preheat / heat-soak before queued prints (#1468). The scheduler stage runs on the
    # idle printer between FTP upload and start_print. Three hardware tiers: chamber heater
    # (H2C/H2D/H2D Pro/H2S/X2D/X1E) set_ctt → wait for chamber sensor → soak; chamber sensor
    # only (X1C/P2S) M140 → wait for radiant warm-up OR timeout → soak; no chamber sensor
    # (P1S/P1P/A1/A1 Mini) M140 → fixed soak timer. Chamber target derives per-print from
    # the filaments the print loads (max across the feeds its AMS mapping names); 0 skips the
    # chamber phase but keeps the bed phase + soak. Per-item preheat_chamber_target_override
    # bypasses the derivation.
    preheat_enabled: bool = Field(
        default=False,
        description="Master toggle / default for new queue items. Per-item preheat_override can flip the decision per print.",
    )
    preheat_filament_targets: str = Field(
        default="",
        description=(
            "JSON map of normalized filament type -> chamber target degC. Empty = bundled defaults "
            "(PLA/PETG/TPU/PVA: 0, PETG-CF: 40, ABS/ASA: 45, PA/PC/PC-FR: 50, PA-CF: 55, default: 0). "
            "The print gets the max across the filaments it loads; 0 disables the chamber phase for that print."
        ),
    )
    preheat_max_wait_seconds: int = Field(
        default=900,
        ge=60,
        le=3600,
        description="Max time to wait for the chamber to reach target before falling through to soak (radiant heating on X1C/P2S can take 15-30 min).",
    )
    preheat_soak_seconds: int = Field(
        default=300,
        ge=0,
        le=1800,
        description="Hold time at temperature after the chamber reaches target (or after max_wait elapses). 0 = no soak.",
    )
    queue_drying_block: bool = Field(
        default=False,
        description="Block queue until drying completes (when disabled, prints take priority over drying)",
    )
    ambient_drying_enabled: bool = Field(
        default=False,
        description="Automatically dry AMS filament on idle printers when humidity exceeds threshold, regardless of queue",
    )
    print_drying_enabled: bool = Field(
        default=False,
        description=(
            "Allow auto-drying to also fire on a printer that is currently printing, "
            "when its model+firmware supports concurrent drying (H2D 01.03.00.00+, "
            "H2C/H2S/P2S/H2D Pro 01.02.00.00+, X2D/A2L 01.01.00.00+, X1C 01.11.02.00+). "
            "Drying temperature is automatically capped 5 degC below the idle preset "
            "(floor 40 degC) to protect spools during print."
        ),
    )
    auto_drying_sustained_minutes: int = Field(
        default=15,
        ge=0,
        le=240,
        description=(
            "Minutes an AMS unit must read above its humidity threshold before auto-drying "
            "starts a cycle no scheduled job is waiting for (rides out the spike from opening "
            "the lid). 0 = start on the first reading. The scheduler's fallback is "
            "print_scheduler.AUTO_DRY_SUSTAINED_DEFAULT_MINUTES - keep the two equal."
        ),
    )
    drying_presets: str = Field(
        default="",
        description="JSON blob of drying presets per filament type (empty = use built-in defaults)",
    )
    ams_humidity_thresholds: str = Field(
        default="",
        description=(
            "JSON blob of per-filament-type humidity trigger thresholds for auto-drying and alarms. "
            'Shape: {"default": int, "PLA": int, "ASA": int, ...}. '
            "Empty = fall back to ams_humidity_fair for all types."
        ),
    )
    zigbee_sensor_reporting: str = Field(
        default="",
        description=(
            "JSON blob of Zigbee sensor reporting parameters per measurement. "
            'Shape: {"temperature": {"min_interval": int, "max_interval": int, "reportable_change": float}, ...}. '
            "reportable_change is in the measurement's display unit (°C, %, ppm, µg/m³). "
            "Empty, or any missing field, falls back to the registry defaults."
        ),
    )
    zigbee_sensor_stale_multiplier: str = Field(
        default="2",
        description="A Zigbee sensor reading older than this multiple of its reporting max_interval is stale.",
    )
    zigbee_sensor_poll_seconds: str = Field(
        default="30",
        description=(
            "Poll cadence for MAINS-powered Zigbee sensors, jittered like the plug poller. "
            "Battery sensors are never polled on a timer: they are asleep, and each attempt would "
            "hold the shared radio until it timed out."
        ),
    )

    # Scheduled local backup (upstream #884)
    local_backup_enabled: bool = Field(default=False, description="Enable scheduled local backups")
    local_backup_schedule: str = Field(default="daily", description="Backup frequency: hourly, daily, weekly")
    local_backup_time: str = Field(default="03:00", description="Time of day for daily/weekly backups (HH:MM, 24h)")
    local_backup_retention: int = Field(default=5, description="Number of backup files to keep (1-100)")
    local_backup_path: str = Field(default="", description="Backup output directory (empty = DATA_DIR/backups)")

    # Staggered start settings (electrical load management for farms)
    stagger_enabled: bool = Field(
        default=False, description="Enable staggered start to limit concurrent printer heating"
    )
    stagger_concurrent: int = Field(default=2, description="Default simultaneous heating limit; groups may override it")
    stagger_interval_minutes: int = Field(
        default=5, description="How long (minutes) a slot is still held after the bed is hot, or after the start"
    )
    stagger_wait_for_bed: bool = Field(
        default=True,
        description="The interval begins when the bed reaches its target temp (±1°C). When off, with the start.",
    )
    stagger_strict_for_direct_dispatch: bool = Field(
        default=False,
        description="A direct print over the stagger cap is refused instead of waiting for a slot",
    )
    # ETA forecast allowances (vault 60-specs/farm-forecast-v2-spec §7). Read only
    # by ``services/farm_forecast.load_snapshot``; the queue never reads them.
    forecast_upload_seconds: int = Field(
        default=120,
        ge=0,
        le=3600,
        description=(
            "Seconds the ETA forecast adds before every print that has not started yet, for sending the file "
            "to the printer. The preheat stage is added on top from its own settings."
        ),
    )
    forecast_operator_absence_enabled: bool = False
    forecast_operator_absence_start: str = Field(default="23:00", pattern=OPERATOR_TIME_PATTERN)
    forecast_operator_absence_end: str = Field(default="08:00", pattern=OPERATOR_TIME_PATTERN)
    forecast_operator_timezone: OperatorTimezone = Field(default_factory=lambda: str(server_timezone()))
    forecast_plate_clear_minutes: int = Field(
        default=10,
        ge=0,
        le=1440,
        description=(
            "Minutes the ETA forecast allows for the plate-clear confirmation after every print on a printer "
            "that requires it. 0 = assume the plate is cleared at once."
        ),
    )
    # Staggered start by group — electrical phases. Design:
    # docs/superpowers/specs/2026-09-05-stagger-groups-design.md. The id lists
    # are JSON arrays kept as strings like every structured setting here;
    # services/stagger_groups.py parses them.
    stagger_split_by_tags: bool = Field(default=False, description="Cap concurrent starts per chosen printer tag")
    stagger_group_tag_ids: str = Field(
        default="[]", description="JSON array of printer tag ids that are stagger groups"
    )
    stagger_split_by_location: bool = Field(
        default=False, description="Cap concurrent starts per chosen printer location (nearest picked ancestor)"
    )
    stagger_group_location_ids: str = Field(
        default="[]", description="JSON array of printer location ids that are stagger groups"
    )
    # Per-group cap overrides (spec 2026-09-06): JSON objects of id → cap. An
    # absent id means the global ``stagger_concurrent``. Kept beside the id
    # lists because the override is a stagger concern, not a property of the tag.
    stagger_tag_limits: str = Field(default="{}", description="JSON object: printer tag id → max concurrent starts")
    stagger_location_limits: str = Field(
        default="{}", description="JSON object: printer location id → max concurrent starts"
    )

    # What a printer adds to its groups while it heats (services/stagger_groups.load_for): its own
    # ``printers.stagger_load``, else its model's number here, else the default. The units are the
    # operator's -- points or watts -- and the limits are in the same ones.
    stagger_default_load: int = Field(default=1, description="Load of a printer whose model has no number of its own")
    stagger_model_loads: str = Field(
        default="{}", description="JSON object: printer model → its load in a staggered-start group"
    )

    # Print modal settings
    per_printer_mapping_expanded: bool = Field(
        default=False, description="Expand custom filament mapping by default in print modal"
    )

    queue_printer_view: Literal["classic", "conveyor"] = "classic"

    # Customer order progress display
    order_progress_view: Literal["classic", "stacked", "separate", "both"] = "classic"

    # Date/time display format
    date_format: str = Field(default="system", description="Date format: system, us, eu, iso")
    time_format: str = Field(default="system", description="Time format: system, 12h, 24h")

    # Default printer for operations
    default_printer_id: int | None = Field(default=None, description="Default printer ID for uploads, reprints, etc.")

    # Slicer connector (OrcaBamDude): the kill switch stops new submissions and uploads; reading and cancelling
    # what exists stays available. Camera streams by API key are not connector work and do not ask it. The upload cap never exceeds the measured ceiling.
    connector_enabled: bool = Field(default=True, description="Accept new work from the slicer connector")
    connector_max_upload_bytes: int = Field(
        default=100 * 1024 * 1024,
        ge=1024 * 1024,
        le=512 * 1024 * 1024,
        description="Largest file the slicer connector may upload, in bytes",
    )

    # Virtual Printer
    virtual_printer_enabled: bool = Field(default=False, description="Enable virtual printer for slicer uploads")
    virtual_printer_access_code: str = Field(default="", description="Access code for virtual printer authentication")
    virtual_printer_mode: str = Field(
        default="file_manager",
        description="Mode: 'print_queue' (archive + push directly to a per-printer queue), 'auto_queue' (archive + drop into the auto-queue router), 'file_manager' (save to library), or 'proxy' (transparent forward to a real printer)",
    )
    virtual_printer_archive_name_source: str = Field(
        default="metadata",
        description="Source for the archive's display name on virtual-printer uploads: 'metadata' uses the 3MF's embedded print_name (default, matches Bambu's behavior), 'filename' uses the filename Bambu Studio sent over FTP (lets users rename via the slicer's 'send to printer' dialog).",
    )
    virtual_printer_connect_instructions: str = Field(
        default="",
        max_length=4000,
        description="Markdown the Connect slicer page shows every person above their virtual printers (N37, upstream #3602), e.g. 'connect to the VPN first'. Empty: none.",
    )

    # Dark mode theme settings
    dark_style: str = Field(default="classic", description="Dark mode style: classic, glow, vibrant")
    dark_background: str = Field(
        default="neutral", description="Dark mode background: neutral, warm, cool, oled, slate, forest"
    )
    dark_accent: str = Field(default="green", description="Dark mode accent: green, teal, blue, orange, purple, red")

    # Light mode theme settings
    light_style: str = Field(default="classic", description="Light mode style: classic, glow, vibrant")
    light_background: str = Field(default="neutral", description="Light mode background: neutral, warm, cool")
    light_accent: str = Field(default="green", description="Light mode accent: green, teal, blue, orange, purple, red")

    # FTP retry settings for unreliable WiFi connections
    ftp_retry_enabled: bool = Field(default=True, description="Enable automatic retry for FTP operations")
    ftp_retry_count: int = Field(default=3, description="Number of retry attempts for FTP operations (1-10)")
    ftp_retry_delay: int = Field(default=2, description="Seconds to wait between FTP retry attempts (1-30)")
    ftp_timeout: int = Field(default=30, description="FTP connection timeout in seconds (10-300)")

    # MQTT Relay settings for publishing events to external broker
    mqtt_enabled: bool = Field(default=False, description="Enable MQTT event publishing to external broker")
    mqtt_broker: str = Field(default="", description="MQTT broker hostname or IP address")
    mqtt_port: int = Field(default=1883, description="MQTT broker port (default 1883, TLS typically 8883)")
    mqtt_username: str = Field(default="", description="MQTT username for authentication (optional)")
    mqtt_password: str = Field(default="", description="MQTT password for authentication (optional)")
    mqtt_topic_prefix: str = Field(default="bamdude", description="Topic prefix for all published messages")
    mqtt_use_tls: bool = Field(default=False, description="Use TLS/SSL encryption for MQTT connection")
    mqtt_tls_verify: bool = Field(
        default=False,
        description="Check the broker's certificate and host name against the system's trusted authorities",
    )
    mqtt_ha_discovery_enabled: bool = Field(
        default=False, description="Publish Home Assistant MQTT discovery messages for the printers (upstream #3724)"
    )
    mqtt_ha_discovery_prefix: str = Field(default="homeassistant", description="Home Assistant's MQTT discovery prefix")
    panda_breath_enabled: bool = Field(
        default=False, description="Follow BIQU Panda Breath heaters on the MQTT broker above (upstream #1466)"
    )

    # External URL for notifications
    # Where the compose file lives on the host, for the update instructions.
    # Never read by BamDude itself — see the validator on the update schema.
    docker_compose_dir: str = Field(
        default="", description="Host directory holding docker-compose.yml, shown in the update command"
    )

    external_url: str = Field(
        default="", description="External URL where BamDude is accessible (for notification images)"
    )

    # Home Assistant integration for smart plug control
    ha_enabled: bool = Field(
        default=False,
        description="Enable the Home Assistant integration: smart plugs, sensors and notifications sent through it",
    )
    ha_url: str = Field(default="", description="Home Assistant URL (e.g., http://192.168.1.100:8123)")
    ha_token: str = Field(default="", description="Home Assistant Long-Lived Access Token")
    ha_url_from_env: bool = Field(default=False, description="Whether HA URL is set via HA_URL environment variable")
    ha_token_from_env: bool = Field(
        default=False, description="Whether HA token is set via HA_TOKEN environment variable"
    )
    ha_env_managed: bool = Field(
        default=False, description="Whether HA integration is fully managed by environment variables"
    )

    # File Manager / Library settings
    library_disk_warning_gb: float = Field(
        default=5.0,
        description="Show warning when free disk space falls below this threshold (GB)",
    )
    library_all_files_recursive: bool = Field(
        default=False,
        description=(
            "In the File Manager 'All Files' view, list files from every subfolder "
            "recursively. When off (default), 'All Files' shows only root-level files."
        ),
    )
    firmware_batch_concurrency: int = Field(
        default=2,
        ge=1,
        le=10,
        description="Max printers updated in parallel during a bulk firmware run (TLS-handshake budget).",
    )

    # Camera view settings
    camera_view_mode: str = Field(
        default="window",
        description="Camera view mode: 'window' opens in new browser window, 'embedded' shows overlay on main screen",
    )

    # Preferred slicer application (server-side / API sidecar slicer)
    # Where slicing RUNS. ⚠️ Orthogonal to ``preferred_slicer``, which only says
    # which slicer BINARY the sidecar drives: an execution site is not a binary
    # choice. Kept as its own key so the two never have to encode impossible
    # combinations.
    #
    # Only "sidecar" is implemented today; the slice dialog offers a per-job
    # choice once more than one engine exists, and hides the control entirely
    # while there is only one.
    slice_engine: str = Field(
        default="sidecar",
        description="Default execution site for slicing: 'sidecar' (server-side API).",
    )
    preferred_slicer: str = Field(
        default="bambu_studio",
        description="Slicer used for the server-side API / sidecar: 'bambu_studio' or 'orcaslicer'",
    )
    # "Open in Slicer" desktop URI handler — independent of the API slicer so a
    # user can slice via the Bambu Studio sidecar but open files locally in
    # OrcaSlicer, or vice versa (#1329). None falls back to ``preferred_slicer``
    # so existing installs behave identically until someone changes it.
    open_in_slicer: str | None = Field(
        default=None,
        description="Desktop slicer for the 'Open in Slicer' button: 'bambu_studio' or 'orcaslicer'. None inherits from preferred_slicer.",
    )

    # Server-side slicing (B.4) — optional opt-in to route the Slice button
    # through the in-app slicer-api sidecar instead of the OS slicer URI scheme.
    use_slicer_api: bool = Field(
        default=False,
        description=(
            "When true, the Slice button across File Manager / Archives / "
            "MakerWorld dispatches a background job to the configured slicer-api "
            "sidecar. Default off so existing installs see no change until they "
            "explicitly stand up the sidecar Compose stack."
        ),
    )
    orcaslicer_api_url: str = Field(
        default="",
        description=(
            "Base URL of the OrcaSlicer-API sidecar (e.g. http://localhost:3003). "
            "Empty string falls back to the SLICER_API_URL env default."
        ),
    )
    bambu_studio_api_url: str = Field(
        default="",
        description=(
            "Base URL of the BambuStudio-API sidecar (e.g. http://localhost:3001). "
            "Empty string falls back to the BAMBU_STUDIO_API_URL env default."
        ),
    )
    slicer_source_orcaslicer: Literal["sidecar", "installed"] = Field(
        default="sidecar",
        description="Where OrcaSlicer runs: 'sidecar' at its address, or 'installed' on the computer BamDude runs on.",
    )
    slicer_source_bambu_studio: Literal["sidecar", "installed"] = Field(
        default="sidecar",
        description="Where Bambu Studio runs: 'sidecar' at its address, or 'installed' on the computer BamDude runs on.",
    )
    # How long to keep waiting on a slice that is not finishing. Measured
    # against the sidecar's progress channel, not total elapsed time — a heavy
    # model can legitimately slice for half an hour, and a wall-clock ceiling
    # cannot tell that apart from a stalled one (#2730). A sidecar too old to
    # report progress falls back to using this as a total-elapsed ceiling, which
    # is the old behaviour with a number the user can change.
    slicer_stall_timeout_minutes: int = Field(
        default=15,
        ge=1,
        le=240,
        description=(
            "Give up on a slice after this many minutes with no progress from the sidecar. "
            "On a sidecar that does not report progress, applies to total slicing time instead."
        ),
    )

    # Prometheus metrics endpoint
    prometheus_enabled: bool = Field(default=False, description="Enable Prometheus metrics endpoint at /metrics")
    prometheus_token: str = Field(
        default="", description="Bearer token for Prometheus metrics authentication (optional)"
    )

    # Inventory low stock threshold
    low_stock_threshold: float = Field(
        default=20.0,
        ge=0.1,
        le=99.9,
        description="Low stock threshold percentage (%) for inventory filtering and display",
    )

    # Session policy (#1706, adapted) — admin ceiling on effective session lifetime
    # (our refresh-token TTL). Default 720 preserves remember-me (30 d).
    session_max_hours: int = Field(
        default=720,
        ge=1,
        le=720,
        description=(
            "Maximum session lifetime in hours for user logins (default 720 = 30 days, max 720). "
            "Caps how long a login stays valid before re-authentication; applies to new logins and on refresh."
        ),
    )

    # Forecasting (upstream #1184): floor applied on top of each SKU's
    # lead-time. Lets the operator set a uniform default ("everything from
    # this supplier takes at least N days") without touching individual SKUs.
    forecast_global_lead_time_days: int = Field(
        default=0,
        ge=0,
        description="Global minimum lead-time in days; combined with per-SKU lead time as max(global, sku)",
    )
    location_sensor_poll_interval: int = Field(default=120, ge=60, le=3600)
    location_sensor_alert_defaults: str = Field(default="")

    # Auto-Print G-code Injection (#422). Per-model snippet library:
    # ``{model: {"start_gcode": "...", "end_gcode": "..."}}`` JSON-encoded.
    # Resolved by background_dispatch when a queue item has gcode_injection=True.
    gcode_snippets: str = Field(
        default="",
        description="JSON: per-model G-code injection snippets {model: {start_gcode, end_gcode}}",
    )

    # User email notifications (requires Advanced Authentication)
    user_notifications_enabled: bool = Field(
        default=True,
        description="Enable user email notifications for print job events (requires Advanced Authentication)",
    )
    notification_submitter_email_enabled: bool = Field(
        default=False,
        description=(
            "Fill {submitted_by_email} in print notifications with the email of the person who sent the job. "
            "Off, it stays empty: whoever may edit templates or providers could otherwise send every "
            "submitter's email to a server of their choosing. Administrators only."
        ),
    )

    # Local login (#1589 / G8-H1) — when False, /auth/login rejects username+password
    # (HTTP 401, generic) and the login page hides the credentials form, leaving only
    # OIDC SSO. LDAP has its own ldap_enabled toggle and is unaffected.
    # BAMDUDE_LOCAL_LOGIN=true on the server bypasses this at the route level (recovery).
    local_login_enabled: bool = Field(
        default=True,
        description=(
            "Allow username + password login on /auth/login. Disable when only SSO should be usable. "
            "BAMDUDE_LOCAL_LOGIN=true on the server overrides this to keep a recovery path open."
        ),
    )

    # LDAP authentication
    ldap_enabled: bool = Field(default=False, description="Enable LDAP authentication")
    ldap_server_url: str = Field(default="", description="LDAP server URL (e.g., ldap://ldap.example.com:389)")
    ldap_bind_dn: str = Field(default="", description="Bind DN for LDAP searches (e.g., cn=admin,dc=example,dc=com)")
    ldap_bind_password: str = Field(default="", description="Bind password for LDAP searches")
    ldap_search_base: str = Field(default="", description="Search base DN (e.g., ou=users,dc=example,dc=com)")
    ldap_user_filter: str = Field(
        default="(sAMAccountName={username})",
        description="LDAP user search filter. {username} is replaced with the login username",
    )
    ldap_security: str = Field(default="starttls", description="LDAP security: 'starttls' or 'ldaps'")
    ldap_group_mapping: str = Field(
        default="",
        description="JSON: LDAP group to BamDude group mapping {ldap_group_dn: bamdude_group_name}",
    )
    ldap_auto_provision: bool = Field(
        default=False,
        description="Auto-create BamDude user on first successful LDAP login",
    )
    ldap_default_group: str = Field(
        default="",
        description="Fallback BamDude group name assigned when an LDAP user authenticates but has no mapped groups. Empty = no fallback.",
    )

    # Obico AI failure detection (#172)
    obico_enabled: bool = Field(default=False, description="Enable Obico AI print failure detection")
    obico_save_detections: bool = Field(default=False, description="Save local Obico evidence frames and history")
    obico_ml_url: str = Field(
        default="",
        description="Self-hosted Obico ML API base URL (e.g., http://192.168.1.10:3333)",
    )
    obico_snapshot_base_url: str = Field(
        default="",
        description=(
            "BamDude's own address as the Obico ML API reaches it (a LAN address or a Docker service name); "
            "empty uses the External URL"
        ),
    )
    obico_ml_token: str = Field(
        default="",
        description=(
            "Bearer token for the Obico ML API, matching the server's ML_API_TOKEN "
            "environment variable. Empty when the server runs without one."
        ),
    )
    obico_sensitivity: str = Field(
        default="medium",
        description="Detection sensitivity: 'low', 'medium', or 'high' (adjusts LOW/HIGH thresholds)",
    )
    obico_action: str = Field(
        default="notify",
        description="Action on detected failure: 'notify', 'pause', or 'pause_and_off'",
    )
    obico_poll_interval: int = Field(
        default=10,
        ge=5,
        le=120,
        description="Seconds between detection checks while a print is running",
    )
    obico_enabled_printers: str = Field(
        default="",
        description="JSON array of printer IDs to monitor (empty = all connected printers)",
    )

    # OctoEverywhere AI failure detection (upstream Bambuddy v1.3.0). One provider at a time:
    # enabling it switches Obico off in the same save, and the other way round.
    octoeverywhere_enabled: bool = Field(default=False, description="Enable OctoEverywhere AI print failure detection")
    octoeverywhere_api_key: str = Field(default="", description="OctoEverywhere Gadget API key")
    octoeverywhere_poll_interval: int = Field(
        default=20, ge=5, le=30, description="Seconds between inspections, subject to the server's minimum interval"
    )
    octoeverywhere_confidence: str = Field(
        default="medium",
        description=(
            "Confidence OctoEverywhere needs before suggesting a warning or pause: lowest, low, medium, high, "
            "or highest (API levels 1-5). Lower reports sooner with more false positives."
        ),
    )
    octoeverywhere_action: str = Field(
        default="notify", description="Action on failure: notify, pause, or pause_and_off"
    )
    octoeverywhere_enabled_printers: str = Field(
        default="", description="JSON array of printer IDs to monitor (empty = all connected printers)"
    )

    # Default sidebar order (admin-set for all users)
    default_sidebar_order: str = Field(
        default="",
        description="JSON object with 'order' key containing array of sidebar item IDs (empty = no default)",
    )


class AppSettingsRead(AppSettings):
    """Public projection. Runtime settings retain their private secret fields."""

    mqtt_password: str = Field(default="", exclude=True)
    ha_token: str = Field(default="", exclude=True)
    ldap_bind_password: str = Field(default="", exclude=True)
    obico_ml_token: str = Field(default="", exclude=True)
    octoeverywhere_api_key: str = Field(default="", exclude=True)
    prometheus_token: str = Field(default="", exclude=True)
    virtual_printer_access_code: str = Field(default="", exclude=True)
    mqtt_password_configured: bool = False
    ha_token_configured: bool = False
    ldap_bind_password_configured: bool = False
    obico_ml_token_configured: bool = False
    octoeverywhere_api_key_configured: bool = False
    prometheus_token_configured: bool = False
    virtual_printer_access_code_configured: bool = False
    ha_url_configured: bool = False
    ha_url_opaque: bool = False
    obico_ml_url_configured: bool = False
    obico_ml_url_opaque: bool = False
    ldap_server_url_configured: bool = False
    ldap_server_url_opaque: bool = False


class AppSettingsUpdate(BaseModel):
    """Schema for updating settings (all fields optional)."""

    model_config = {"extra": "forbid"}

    secret_actions: dict[str, Literal["keep", "clear", "replace"]] | None = None

    @field_validator("*")
    @classmethod
    def validate_storable_text(cls, value):
        # Before the save decides anything (acceptance A16); the Git restore's plan asks the same.
        if isinstance(value, str) and not storable_text(value):
            raise ValueError("Text contains a character that cannot be stored")
        return value

    @field_validator("ha_url", "obico_ml_url", "ldap_server_url")
    @classmethod
    def validate_credential_base_url(cls, value):
        if opaque_service_url(value):
            raise ValueError("Base URL must not contain credentials, query parameters or fragments")
        return value

    mcp_enabled: bool | None = None
    mcp_allow_http: bool | None = None
    # Request-only acknowledgements; never persisted or returned with settings.
    mcp_http_risk_acknowledged: bool = False
    mcp_http_trusted_network_acknowledged: bool = False
    mcp_endpoint_url: str | None = None
    mcp_allowed_hosts: list[str] | None = Field(default=None, max_length=32)
    mcp_allowed_origins: list[str] | None = Field(default=None, max_length=32)

    @field_validator("mcp_endpoint_url")
    @classmethod
    def validate_mcp_endpoint(cls, value):
        if value is None:
            raise ValueError("MCP endpoint cannot be null")
        # Validate syntax here; the route checks the effective persisted policy,
        # including partial updates, before writing any settings.
        return canonical_endpoint(value, allow_http=True)

    @field_validator("mcp_allow_http")
    @classmethod
    def validate_mcp_allow_http(cls, value):
        if value is None:
            raise ValueError("MCP HTTP permission cannot be null")
        return value

    @field_validator("mcp_allowed_hosts", "mcp_allowed_origins")
    @classmethod
    def validate_mcp_lists(cls, value, info):
        if value is None:
            raise ValueError("MCP allowlists cannot be null")
        config_name = info.field_name.removeprefix("mcp_")
        config = McpConfig.model_validate({config_name: value})
        return getattr(config, config_name)

    save_thumbnails: bool | None = None
    capture_finish_photo: bool | None = None
    camera_light_auto: bool | None = None
    camera_light_auto_obico: bool | None = None
    delete_timelapse_after_attach: bool | None = None
    archive_3mf_retention_enabled: bool | None = None
    archive_3mf_retention_days: int | None = Field(default=None, ge=1)
    log_retention_days: int | None = Field(default=None, ge=1, le=365)
    slow_query_ms: int | None = Field(default=None, ge=0, le=60000)
    slow_request_ms: int | None = Field(default=None, ge=0, le=600000)
    runout_zero_point_enabled: bool | None = None
    runout_archive_spool_enabled: bool | None = None
    ams_sync_bidirectional: bool | None = None
    runout_purge_grams: int | None = Field(default=None, ge=0, le=500)
    usage_events_retention_hours: int | None = Field(default=None, ge=1, le=8760)
    default_filament_cost: float | None = None
    currency: str | None = None
    energy_cost_per_kwh: float | None = None
    energy_price_source: Literal["fixed", "homeassistant"] | None = None
    energy_price_ha_entity: str | None = Field(default=None, max_length=255, pattern=ENERGY_PRICE_ENTITY_PATTERN)

    @field_validator("energy_price_source", "energy_price_ha_entity")
    @classmethod
    def energy_price_source_not_null(cls, value):
        if value is None:
            raise ValueError("Electricity price source settings cannot be null")
        return value

    document_supplier_name: str | None = Field(default=None, max_length=255)
    document_supplier_address: str | None = Field(default=None, max_length=255)
    document_supplier_phone: str | None = Field(default=None, max_length=255)
    document_supplier_code: str | None = Field(default=None, max_length=255)
    document_supplier_iban: str | None = Field(default=None, max_length=255)
    spoolman_enabled: bool | None = None
    zigbee_enabled: bool | None = None
    device_labels_enabled: bool | None = None
    maintenance_confirm_reset: bool | None = None
    extended_maintenance_enabled: bool | None = None
    zigbee_transport: str | None = None
    zigbee_path: str | None = None
    spoolman_url: str | None = None
    spoolman_sync_mode: str | None = None
    spoolman_disable_weight_sync: bool | None = None
    spoolman_report_partial_usage: bool | None = None
    auto_add_unknown_rfid: bool | None = None
    disable_filament_warnings: bool | None = None
    spool_display_template: str | None = None
    spool_sort_order: str | None = None
    check_updates: bool | None = None
    check_printer_firmware: bool | None = None
    include_beta_updates: bool | None = None
    local_login_enabled: bool | None = None  # #1589
    telemetry_enabled: bool | None = None
    language: str | None = None
    bed_cooled_threshold: float | None = None
    pause_warning_minutes: int | None = Field(default=None, ge=0, le=120)
    outcome_reminder_after_minutes: int | None = Field(default=None, ge=5, le=10080)
    ams_humidity_good: int | None = None
    ams_humidity_fair: int | None = None
    ams_temp_good: float | None = None
    ams_temp_fair: float | None = None
    ams_temp_alarm: float | None = None
    # At least one day: zero would put the cutoff at now and wipe the history.
    ams_history_retention_days: int | None = Field(default=None, ge=1)
    inbox_retention_days: int | None = Field(default=None, ge=1, le=365)
    plug_power_history_retention_days: int | None = Field(default=None, ge=1, le=365)
    sensor_history_retention_days: int | None = Field(default=None, ge=1, le=365)
    plug_power_sample_seconds: int | None = Field(default=None, ge=10, le=3600)
    plug_stall_reminder_hours: int | None = Field(default=None, ge=0, le=720)
    printer_sensor_history_retention_days: int | None = Field(default=None, ge=1)
    prefer_lowest_filament: bool | None = None
    queue_shortest_first: bool | None = None
    queue_loaded_filament_first: bool | None = None
    # A null is sent on purpose here: it is "no limit", stored as "None" and read back as null.
    queue_max_wait_hours: int | None = Field(default=None, ge=1, le=8760)
    queue_reread_unidentified_spools: bool | None = None
    filament_override_inventory: bool | None = None
    queue_group_batches: bool | None = None
    auto_queue_rebalance_models: bool | None = None
    auto_queue_return_failed: StrictBool | None = None
    auto_queue_compatible_models: bool | None = None
    model_dispatch_order: Literal["fewest_hours", "most_hours", "least_recently_used", "priority"] | None = None

    @field_validator("model_dispatch_order")
    @classmethod
    def dispatch_order_not_null(cls, value):
        if value is None:
            raise ValueError("The printer order for AutoQueue jobs cannot be null")
        return value

    @field_validator("auto_queue_return_failed")
    @classmethod
    def return_failed_not_null(cls, value):
        if value is None:
            raise ValueError("AutoQueue failed-return setting cannot be null")
        return value

    default_force_color_match: bool | None = None
    auto_order_for_batches: bool | None = None
    preheat_enabled: bool | None = None
    preheat_filament_targets: str | None = None
    preheat_max_wait_seconds: int | None = Field(default=None, ge=60, le=3600)
    preheat_soak_seconds: int | None = Field(default=None, ge=0, le=1800)
    queue_drying_enabled: bool | None = None
    queue_drying_block: bool | None = None
    ambient_drying_enabled: bool | None = None
    print_drying_enabled: bool | None = None
    auto_drying_sustained_minutes: int | None = Field(default=None, ge=0, le=240)
    drying_presets: str | None = None
    ams_humidity_thresholds: str | None = None
    zigbee_sensor_reporting: str | None = None
    zigbee_sensor_stale_multiplier: str | None = None
    zigbee_sensor_poll_seconds: str | None = None
    stagger_enabled: bool | None = None
    stagger_concurrent: int | None = Field(default=None, ge=1, le=100_000)
    stagger_interval_minutes: int | None = None
    stagger_wait_for_bed: bool | None = None
    stagger_strict_for_direct_dispatch: bool | None = None
    forecast_upload_seconds: int | None = Field(default=None, ge=0, le=3600)
    forecast_operator_absence_enabled: bool | None = None
    forecast_operator_absence_start: str | None = Field(default=None, pattern=OPERATOR_TIME_PATTERN)
    forecast_operator_absence_end: str | None = Field(default=None, pattern=OPERATOR_TIME_PATTERN)
    forecast_operator_timezone: OperatorTimezone | None = None
    forecast_plate_clear_minutes: int | None = Field(default=None, ge=0, le=1440)
    stagger_split_by_tags: bool | None = None
    stagger_group_tag_ids: str | None = None
    stagger_split_by_location: bool | None = None
    stagger_group_location_ids: str | None = None
    stagger_tag_limits: str | None = None
    stagger_location_limits: str | None = None
    stagger_default_load: int | None = Field(default=None, ge=1, le=100_000)
    stagger_model_loads: str | None = None
    per_printer_mapping_expanded: bool | None = None
    date_format: str | None = None
    order_progress_view: Literal["classic", "stacked", "separate", "both"] | None = None

    queue_printer_view: Literal["classic", "conveyor"] | None = None

    @field_validator("queue_printer_view")
    @classmethod
    def queue_printer_view_not_null(cls, value):
        if value is None:
            raise ValueError("The printer queue view cannot be null")
        return value

    @field_validator("order_progress_view")
    @classmethod
    def order_progress_view_not_null(cls, value):
        if value is None:
            raise ValueError("The order progress view cannot be null")
        return value

    time_format: str | None = None
    default_printer_id: int | None = None
    connector_enabled: bool | None = None
    connector_max_upload_bytes: int | None = Field(default=None, ge=1024 * 1024, le=512 * 1024 * 1024)
    virtual_printer_enabled: bool | None = None
    virtual_printer_access_code: str | None = None
    virtual_printer_mode: str | None = None
    virtual_printer_archive_name_source: str | None = None
    virtual_printer_connect_instructions: str | None = Field(default=None, max_length=4000)
    dark_style: str | None = None
    dark_background: str | None = None
    dark_accent: str | None = None
    light_style: str | None = None
    light_background: str | None = None
    light_accent: str | None = None
    ftp_retry_enabled: bool | None = None
    ftp_retry_count: int | None = None
    ftp_retry_delay: int | None = None
    ftp_timeout: int | None = None
    telegram_registration_open: bool | None = None
    mqtt_enabled: bool | None = None
    mqtt_broker: str | None = None
    mqtt_port: int | None = None
    mqtt_username: str | None = None
    mqtt_password: str | None = None
    mqtt_topic_prefix: str | None = None
    mqtt_use_tls: bool | None = None
    mqtt_tls_verify: bool | None = None
    mqtt_ha_discovery_enabled: bool | None = None
    mqtt_ha_discovery_prefix: str | None = None
    panda_breath_enabled: bool | None = None
    external_url: str | None = None
    docker_compose_dir: str | None = None
    ha_enabled: bool | None = None
    ha_url: str | None = None
    ha_token: str | None = None
    library_disk_warning_gb: float | None = None
    library_all_files_recursive: bool | None = None
    firmware_batch_concurrency: int | None = None
    camera_view_mode: str | None = None
    slice_engine: str | None = None
    preferred_slicer: str | None = None
    open_in_slicer: str | None = None
    use_slicer_api: bool | None = None
    orcaslicer_api_url: str | None = None
    bambu_studio_api_url: str | None = None
    slicer_source_orcaslicer: Literal["sidecar", "installed"] | None = None
    slicer_source_bambu_studio: Literal["sidecar", "installed"] | None = None

    @field_validator("slicer_source_orcaslicer", "slicer_source_bambu_studio")
    @classmethod
    def slicer_source_not_null(cls, value):
        if value is None:
            raise ValueError("Where a slicer runs cannot be null")
        return value

    slicer_stall_timeout_minutes: int | None = Field(default=None, ge=1, le=240)
    prometheus_enabled: bool | None = None
    prometheus_token: str | None = None
    low_stock_threshold: float | None = Field(default=None, ge=0.1, le=99.9)
    session_max_hours: int | None = Field(default=None, ge=1, le=720)
    forecast_global_lead_time_days: int | None = Field(default=None, ge=0)
    location_sensor_poll_interval: int | None = Field(default=None, ge=60, le=3600)
    location_sensor_alert_defaults: str | None = Field(default=None, max_length=2000)
    user_notifications_enabled: bool | None = None
    notification_submitter_email_enabled: bool | None = None
    ldap_enabled: bool | None = None
    ldap_server_url: str | None = None
    ldap_bind_dn: str | None = None
    ldap_bind_password: str | None = None
    ldap_search_base: str | None = None
    ldap_user_filter: str | None = None
    ldap_security: str | None = None
    ldap_group_mapping: str | None = None
    ldap_auto_provision: bool | None = None
    ldap_default_group: str | None = None
    local_backup_enabled: bool | None = None
    local_backup_schedule: str | None = None
    local_backup_time: str | None = None
    local_backup_retention: int | None = None
    local_backup_path: str | None = None
    obico_enabled: bool | None = None
    obico_save_detections: bool | None = None
    obico_ml_url: str | None = None
    obico_snapshot_base_url: str | None = None
    obico_ml_token: str | None = None
    obico_sensitivity: str | None = None
    obico_action: str | None = None
    obico_poll_interval: int | None = Field(default=None, ge=5, le=120)
    obico_enabled_printers: str | None = None
    octoeverywhere_enabled: bool | None = None
    octoeverywhere_api_key: str | None = None
    octoeverywhere_poll_interval: int | None = Field(default=None, ge=5, le=30)
    octoeverywhere_confidence: str | None = None
    octoeverywhere_action: str | None = None
    octoeverywhere_enabled_printers: str | None = None
    default_sidebar_order: str | None = None
    gcode_snippets: str | None = None

    @field_validator(*LAN_SERVICE_URL_SETTINGS)
    @classmethod
    def validate_lan_service_url(cls, v: str | None, info) -> str | None:
        """Validate outbound service URLs on save, not at request time.

        A bad value is then rejected with a message naming the field, instead of
        failing opaquely when the integration next runs. Every one of these
        services is commonly self-hosted on the same host or LAN as BamDude, so
        the LAN-service policy applies: loopback and RFC-1918 stay permitted,
        while cloud-metadata endpoints, numeric-encoded IPs, IPv4-mapped IPv6 and
        non-HTTP schemes are rejected.
        """
        if not v:
            return v  # empty means "not configured" — nothing to validate
        from backend.app.api.routes._url_safety import assert_safe_lan_service_url

        assert_safe_lan_service_url(v, label=info.field_name)
        return v

    @field_validator("docker_compose_dir")
    @classmethod
    def validate_docker_compose_dir(cls, v: str | None) -> str | None:
        """Keep the copy-and-paste update command free of shell injection.

        ⚠️ Validated on the WRITE path only. Doing it on the read schema as well
        would mean a single bad row — however it got there — 500s the entire
        settings GET and takes the app down with it, which is a worse outcome
        than rendering a string that has to be pasted into a shell by hand
        before it does anything at all.
        """
        if v is None or not v.strip():
            return v
        candidate = v.strip()
        if len(candidate) > _COMPOSE_DIR_MAX_LEN:
            raise ValueError(f"Compose directory must be at most {_COMPOSE_DIR_MAX_LEN} characters")
        if not _COMPOSE_DIR_ALLOWED.match(candidate):
            raise ValueError(
                "Compose directory may only contain path characters (letters, digits, space, and - _ . / \\ : ~)"
            )
        # ⚠️ A trailing backslash is the one survivor that would still break the
        # frontend's double-quoting: `cd "/opt/bam dude\"` escapes the closing
        # quote and swallows the rest of the line. Harmless — the shell just
        # waits for a terminator rather than running anything — but the operator
        # would be left staring at a continuation prompt, so refuse it here
        # rather than shipping a command that cannot work.
        if candidate.endswith("\\"):
            raise ValueError("Compose directory must not end with a backslash")
        return candidate

    @field_validator("gcode_snippets")
    @classmethod
    def validate_gcode_snippets(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return v
        try:
            parsed = json.loads(v)
        except json.JSONDecodeError:
            raise ValueError("gcode_snippets must be valid JSON or empty")
        if not isinstance(parsed, dict):
            raise ValueError("gcode_snippets must be a JSON object keyed by printer model")
        return v

    @field_validator("ldap_group_mapping")
    @classmethod
    def validate_ldap_group_mapping(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return v
        try:
            parsed = json.loads(v)
        except json.JSONDecodeError:
            raise ValueError("ldap_group_mapping must be valid JSON or empty")
        if not isinstance(parsed, dict):
            raise ValueError("ldap_group_mapping must be a JSON object mapping LDAP group DNs to BamDude group names")
        return v

    @field_validator("obico_enabled_printers", "octoeverywhere_enabled_printers")
    @classmethod
    def validate_obico_enabled_printers(cls, v: str | None, info: ValidationInfo) -> str | None:
        if v is None or v == "":
            return v
        try:
            parsed = json.loads(v)
        except json.JSONDecodeError:
            raise ValueError(f"{info.field_name} must be valid JSON or empty")
        # ``type is int``: a JSON ``true`` is an int to isinstance, and reads as printer 1.
        if not isinstance(parsed, list) or not all(type(item) is int and item > 0 for item in parsed):
            raise ValueError(f"{info.field_name} must be a JSON array of printer IDs (integers)")
        return v

    @field_validator("octoeverywhere_api_key")
    @classmethod
    def validate_octoeverywhere_api_key(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip()
        if any(ord(char) < 33 or ord(char) > 126 for char in v):
            raise ValueError("octoeverywhere_api_key must contain only printable ASCII characters without spaces")
        return v

    @field_validator("octoeverywhere_confidence")
    @classmethod
    def validate_octoeverywhere_confidence(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if v not in ("lowest", "low", "medium", "high", "highest"):
            raise ValueError("octoeverywhere_confidence must be 'lowest', 'low', 'medium', 'high', or 'highest'")
        return v

    @field_validator("stagger_group_tag_ids", "stagger_group_location_ids")
    @classmethod
    def validate_stagger_group_ids(cls, v: str | None) -> str | None:
        """A JSON array of integers, stored sorted and de-duplicated."""
        if v is None:
            return v
        try:
            parsed = json.loads(v or "[]")
        except json.JSONDecodeError:
            raise ValueError("stagger group ids must be a JSON array of integers")
        if not isinstance(parsed, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in parsed):
            raise ValueError("stagger group ids must be a JSON array of integers")
        return json.dumps(sorted(set(parsed)))

    @field_validator("stagger_tag_limits", "stagger_location_limits")
    @classmethod
    def validate_stagger_limits(cls, v: str | None) -> str | None:
        """A JSON object of id → cap. Entries that are not ``int id: int >= 1`` are dropped; a non-object is refused."""
        if v is None:
            return v
        try:
            parsed = json.loads(v or "{}")
        except json.JSONDecodeError:
            raise ValueError("stagger limits must be a JSON object of id: cap")
        if not isinstance(parsed, dict):
            raise ValueError("stagger limits must be a JSON object of id: cap")
        kept: dict[int, int] = {}
        for key, value in parsed.items():
            try:
                ident = int(key)
            except (TypeError, ValueError):
                continue
            if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
                if value > 100_000:
                    raise ValueError("A staggered-start limit can be at most 100000.")
                kept[ident] = value
        return json.dumps({str(k): kept[k] for k in sorted(kept)})

    @field_validator("stagger_model_loads")
    @classmethod
    def validate_stagger_model_loads(cls, v: str | None) -> str | None:
        """A JSON object of printer model → load, keyed by the model's canonical name.

        Strict where the limits above are lenient: a number that quietly went missing would make a
        big printer light.
        """
        if v is None:
            return v
        from backend.app.utils.printer_models import model_key, normalize_model_name

        try:
            parsed = json.loads(v or "{}")
        except json.JSONDecodeError:
            raise ValueError("Printer loads must be a JSON object of model: load.")
        if not isinstance(parsed, dict):
            raise ValueError("Printer loads must be a JSON object of model: load.")
        kept: dict[str, int] = {}
        seen: set[str] = set()
        for raw, value in parsed.items():
            key = model_key(raw)
            if not key:
                raise ValueError("A printer load needs a model.")
            if key in seen:
                raise ValueError("A printer model can have only one load.")
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 100_000:
                raise ValueError("A printer load must be a whole number from 1 to 100000.")
            seen.add(key)
            kept[normalize_model_name(raw) or raw] = value
        return json.dumps(dict(sorted(kept.items())), ensure_ascii=False)

    @field_validator("obico_snapshot_base_url")
    @classmethod
    def validate_obico_snapshot_base_url(cls, v: str | None) -> str | None:
        """A full http(s) address of BamDude itself, or empty to use the External URL.

        The ML API fetches each snapshot from it, so a value without a scheme
        ("bamdude:8000") would only fail later, mid-print, as a snapshot error.
        It is our own address and nothing BamDude requests, so no destination
        policy applies -- a private address or a Docker name is the point.
        """
        if v is None:
            return v
        candidate = v.strip().rstrip("/")
        if not candidate:
            return ""
        error = "obico_snapshot_base_url must be a full http:// or https:// address of BamDude"
        if any(ch.isspace() for ch in candidate):
            raise ValueError(error)
        try:
            parsed = urlsplit(candidate)
            hostname = parsed.hostname
            _ = parsed.port  # raises on a port outside 0-65535
        except ValueError:
            raise ValueError(error) from None
        if parsed.scheme not in ("http", "https") or not hostname:
            raise ValueError(error)
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("obico_snapshot_base_url must not contain credentials, query parameters or fragments")
        return candidate

    @field_validator("obico_sensitivity")
    @classmethod
    def validate_obico_sensitivity(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if v not in ("low", "medium", "high"):
            raise ValueError("obico_sensitivity must be 'low', 'medium', or 'high'")
        return v

    @field_validator("obico_action", "octoeverywhere_action")
    @classmethod
    def validate_obico_action(cls, v: str | None, info: ValidationInfo) -> str | None:
        if v is None:
            return v
        if v not in ("notify", "pause", "pause_and_off"):
            raise ValueError(f"{info.field_name} must be 'notify', 'pause', or 'pause_and_off'")
        return v

    @field_validator("default_sidebar_order")
    @classmethod
    def validate_default_sidebar_order(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return v
        try:
            parsed = json.loads(v)
        except json.JSONDecodeError:
            raise ValueError("default_sidebar_order must be valid JSON or empty")
        if isinstance(parsed, dict):
            order = parsed.get("order")
        elif isinstance(parsed, list):
            order = parsed
        else:
            raise ValueError("default_sidebar_order must be a JSON object with 'order' key or a JSON array")
        if not isinstance(order, list) or not all(isinstance(item, str) for item in order):
            raise ValueError("sidebar order must be an array of strings")
        return v
