from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.core.database import Base


class SmartPlug(Base):
    """Smart plug for printer power control (Tasmota, Home Assistant, MQTT, or REST)."""

    __tablename__ = "smart_plugs"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)  # IPv4/IPv6 (required for Tasmota)

    # Plug type: "tasmota" (default), "homeassistant", "mqtt", or "rest"
    plug_type: Mapped[str] = mapped_column(String(20), default="tasmota")
    # Home Assistant entity ID (e.g., "switch.printer_plug")
    ha_entity_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Home Assistant energy sensor entities (optional, for separate energy sensors)
    ha_power_entity: Mapped[str | None] = mapped_column(String(100), nullable=True)  # sensor.xxx_power
    ha_energy_today_entity: Mapped[str | None] = mapped_column(String(100), nullable=True)  # sensor.xxx_today
    ha_energy_total_entity: Mapped[str | None] = mapped_column(String(100), nullable=True)  # sensor.xxx_total

    # MQTT plug fields (required when plug_type="mqtt")
    # Legacy field - kept for backward compatibility, now use mqtt_power_topic
    mqtt_topic: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )  # e.g., "zigbee2mqtt/shelly-working-room" (deprecated, use mqtt_power_topic)

    # Power monitoring
    mqtt_power_topic: Mapped[str | None] = mapped_column(String(200), nullable=True)  # Topic for power data
    mqtt_power_path: Mapped[str | None] = mapped_column(String(100), nullable=True)  # e.g., "power_l1" or "data.power"
    mqtt_power_multiplier: Mapped[float] = mapped_column(Float, default=1.0)  # Unit conversion for power

    # Energy monitoring
    mqtt_energy_topic: Mapped[str | None] = mapped_column(String(200), nullable=True)  # Topic for energy data
    mqtt_energy_path: Mapped[str | None] = mapped_column(String(100), nullable=True)  # e.g., "energy_l1"
    mqtt_energy_multiplier: Mapped[float] = mapped_column(Float, default=1.0)  # Unit conversion for energy

    # State monitoring
    mqtt_state_topic: Mapped[str | None] = mapped_column(String(200), nullable=True)  # Topic for state data
    mqtt_state_path: Mapped[str | None] = mapped_column(String(100), nullable=True)  # e.g., "state_l1" for ON/OFF
    mqtt_state_on_value: Mapped[str | None] = mapped_column(
        String(50), nullable=True
    )  # What value means "ON" (e.g., "ON", "true", "1")

    # Lifetime (cumulative) energy source. Separate from ``mqtt_energy_path``
    # for the same reason REST has a separate ``rest_energy_total_path``
    # (m110 / upstream #2539): only a lifetime counter may feed
    # ``smart_plug_energy_snapshots``, and which of the two figures a device
    # reports cannot be inferred — Zigbee2MQTT's ``energy`` is cumulative,
    # Tasmota's ``ENERGY.Today`` resets at midnight, and the operator chooses
    # which one the path points at. Feeding a daily counter into lifetime
    # snapshots would make every print spanning midnight record a negative delta.
    mqtt_energy_total_topic: Mapped[str | None] = mapped_column(String(200), nullable=True)
    mqtt_energy_total_path: Mapped[str | None] = mapped_column(String(100), nullable=True)  # e.g., "energy"
    mqtt_energy_total_multiplier: Mapped[float] = mapped_column(Float, default=1.0, server_default="1.0")

    # Control. A plug with no command topic stays monitor-only, which is all
    # this type could do before 0.5.x and remains valid configuration — a clamp
    # meter reporting a printer's draw is not a switch.
    # Payloads are free-form because they belong to the device, not to us:
    # Zigbee2MQTT wants '{"state": "ON"}' on <name>/set, Tasmota wants a bare
    # "ON" on cmnd/<name>/POWER.
    mqtt_command_topic: Mapped[str | None] = mapped_column(String(200), nullable=True)
    mqtt_command_on: Mapped[str | None] = mapped_column(Text, nullable=True)
    mqtt_command_off: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Legacy multiplier - kept for backward compatibility
    mqtt_multiplier: Mapped[float] = mapped_column(Float, default=1.0)  # Deprecated, use mqtt_power_multiplier

    # REST/Webhook plug fields (required when plug_type="rest")
    # Control URLs
    rest_on_url: Mapped[str | None] = mapped_column(String(500), nullable=True)  # Full URL to turn ON
    rest_on_body: Mapped[str | None] = mapped_column(Text, nullable=True)  # Request body for ON
    rest_off_url: Mapped[str | None] = mapped_column(String(500), nullable=True)  # Full URL to turn OFF
    rest_off_body: Mapped[str | None] = mapped_column(Text, nullable=True)  # Request body for OFF
    rest_method: Mapped[str | None] = mapped_column(String(10), nullable=True)  # HTTP method: POST, PUT, GET
    rest_headers: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON string of custom headers
    # Status polling (optional)
    rest_status_url: Mapped[str | None] = mapped_column(String(500), nullable=True)  # GET endpoint for state
    rest_status_path: Mapped[str | None] = mapped_column(String(200), nullable=True)  # JSON path to state value
    rest_status_on_value: Mapped[str | None] = mapped_column(String(50), nullable=True)  # What value means ON
    # Energy monitoring (optional - can use separate URLs or extract from status response)
    rest_power_url: Mapped[str | None] = mapped_column(String(500), nullable=True)  # Separate URL for power data
    rest_power_path: Mapped[str | None] = mapped_column(String(200), nullable=True)  # JSON path for power (watts)
    rest_power_multiplier: Mapped[float] = mapped_column(Float, default=1.0)  # Unit conversion for power
    rest_energy_url: Mapped[str | None] = mapped_column(String(500), nullable=True)  # Separate URL for energy data
    rest_energy_path: Mapped[str | None] = mapped_column(String(200), nullable=True)  # JSON path for energy (kWh)
    rest_energy_multiplier: Mapped[float] = mapped_column(
        Float, default=1.0
    )  # Unit conversion (e.g., 0.001 for Wh→kWh)

    rest_energy_total_path: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )  # JSON path for the LIFETIME energy counter (kWh) — feeds snapshots + per-print energy
    rest_energy_total_multiplier: Mapped[float] = mapped_column(
        Float, default=1.0, server_default="1.0"
    )  # Unit conversion for the lifetime counter (e.g. 0.001 for Wh→kWh)

    # Zigbee plug fields (required when plug_type="zigbee", m115)
    #
    # The IEEE address, not the short NWK one: NWK is reassigned whenever a
    # device rejoins the network, so a persisted NWK would quietly come to point
    # at a different device — or none — after a power cut. IEEE is burned into
    # the radio and never changes.
    #
    # No scaling columns here, unlike MQTT and REST: a Zigbee plug reports its
    # own multiplier/divisor on the Metering cluster, so the device tells us what
    # its counter means instead of the operator having to.
    zigbee_ieee: Mapped[str | None] = mapped_column(String(23), nullable=True)

    # Meter watch (m211, spec plug-meter-watchdog r4). One measurement configuration is a random
    # token and the strict cutoff after which history belongs to it: producers capture the token, the
    # flush drops a fact of another token, and the estimate reads only after the cutoff. Rotated by
    # ``services/meter_source.py`` whenever what the readings mean changes -- never by a rename.
    measurement_source_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    measurement_source_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # How often an MQTT plug is expected to publish its watts; NULL = 300 s (the gap limit is 3x this).
    mqtt_expected_power_interval_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The energy a flat counter must have missed before it is suspected (Wh, >= 100); NULL = 100.
    meter_min_expected_wh: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Whether this plug's firmware may repeat watts after its relay opens; NULL = its type's default.
    phantom_watts_risk: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # The newest counter point the meter-watch sweep has evaluated.
    meter_watch_cursor: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Link to printer (multiple plugs/scripts can be linked to one printer)
    printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id", ondelete="SET NULL"), nullable=True)
    # Whether this plug is the printer's MAINS feed (m110 / upstream #2629).
    # False for accessory plugs on the same printer — a filter, a light, a dryer —
    # so switching one off no longer marks the printer offline and blanks its state
    # to "unknown", which would stall both queue tiers. Defaults True: every plug
    # that existed before this column was treated as the power source.
    controls_printer_power: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")

    # Automation settings
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_on: Mapped[bool] = mapped_column(Boolean, default=True)  # Turn on at print start
    auto_off: Mapped[bool] = mapped_column(Boolean, default=True)  # Turn off at print complete/fail
    auto_off_persistent: Mapped[bool] = mapped_column(Boolean, default=False)  # Keep auto-off enabled between prints

    # Turn-off delay mode: "time" or "temperature"
    off_delay_mode: Mapped[str] = mapped_column(String(20), default="time")
    off_delay_minutes: Mapped[int] = mapped_column(Integer, default=5)  # For time mode
    off_temp_threshold: Mapped[int] = mapped_column(Integer, default=70)  # For temp mode (°C)
    # What temp mode waits for (upstream #3464, m293): "nozzle" or "bed". The
    # bed holds its heat long after the nozzle has cooled, so a plug that cuts
    # power on the nozzle alone drops the printer before the bed is cool
    # enough to take the print off, and before the bed-cooled notification.
    # The bed has its own threshold: nozzle and bed values are far apart.
    off_temp_source: Mapped[str] = mapped_column(String(20), default="nozzle", server_default="nozzle")
    off_bed_temp_threshold: Mapped[int] = mapped_column(Integer, default=35, server_default="35")

    # Auto-off after AMS drying completes (upstream Bambuddy #1349 / m077).
    # Independent of ``auto_off`` (which only fires after a print finishes).
    # Uses its own delay because the AMS chamber is hot after a drying
    # cycle and users may want longer cooldown than the print-finish
    # default of 5 min. Fires whenever any AMS on the linked printer
    # finishes a dry cycle — BamDude doesn't model per-AMS plug routing,
    # the trigger is plug-vs-printer-level.
    auto_off_after_drying: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    off_delay_after_drying_minutes: Mapped[int] = mapped_column(Integer, default=10, server_default="10")

    # Optional auth (some Tasmota configs require it)
    username: Mapped[str | None] = mapped_column(String(50), nullable=True)
    password: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # Power alerts
    power_alert_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    power_alert_high: Mapped[float | None] = mapped_column(Float, nullable=True)  # Alert when power > this (watts)
    power_alert_low: Mapped[float | None] = mapped_column(Float, nullable=True)  # Alert when power < this (watts)
    power_alert_last_triggered: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # Cooldown tracking

    # Schedule (time-based on/off)
    schedule_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    schedule_on_time: Mapped[str | None] = mapped_column(String(5), nullable=True)  # "HH:MM" format
    schedule_off_time: Mapped[str | None] = mapped_column(String(5), nullable=True)  # "HH:MM" format

    # Switchbar visibility
    show_in_switchbar: Mapped[bool] = mapped_column(Boolean, default=False)

    # Printer card visibility (for scripts)
    show_on_printer_card: Mapped[bool] = mapped_column(Boolean, default=True)

    # Status tracking
    last_state: Mapped[str | None] = mapped_column(String(10), nullable=True)  # "ON"/"OFF"
    last_checked: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    auto_off_executed: Mapped[bool] = mapped_column(Boolean, default=False)  # True when auto-off was triggered
    auto_off_pending: Mapped[bool] = mapped_column(Boolean, default=False)  # True when waiting for cooldown
    auto_off_pending_since: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )  # When auto-off was scheduled

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationship
    printer: Mapped["Printer"] = relationship(back_populates="smart_plugs")


from backend.app.models.printer import Printer  # noqa: E402
