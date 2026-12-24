import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, validates

from backend.app.core.database import Base


class APIKey(Base):
    """API key for external webhook access."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_identity: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    contract_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    retired_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    retired_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Immutable, opaque, new on every creation (OrcaBamDude spec r2 §8.1, m216). The numeric id is reused on
    # SQLite after a delete; a connector's receipts are namespaced by this, never by the id. Not a credential.
    connector_identity: Mapped[str] = mapped_column(
        String(36), nullable=False, unique=True, index=True, default=lambda: str(uuid.uuid4())
    )
    name: Mapped[str] = mapped_column(String(100))  # User-friendly name
    # passlib pbkdf2-sha256 hash ("$pbkdf2-sha256$29000$…", ~87 chars) — not the
    # 64-char SHA-256 hex the column was first sized for. PostgreSQL enforces the
    # length, SQLite does not; m167 widens existing PostgreSQL databases.
    key_hash: Mapped[str] = mapped_column(String(255))
    # The key's first 8 characters + "..." for identification: "bd_…", or "bb_…" on keys issued before 2026-09-24
    key_prefix: Mapped[str] = mapped_column(String(16))

    # Owner — keys created via UI are stamped with the creating user's id so
    # cloud-aware routes can resolve "the key's user" and reuse that user's
    # per-user Bambu Cloud token. Nullable for legacy / programmatically
    # provisioned keys (#1182). ON DELETE CASCADE so deleting a user takes
    # their keys with them — SQLite needs an explicit DELETE in the route
    # because PRAGMA foreign_keys is off by default.
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )

    # Permissions
    can_queue: Mapped[bool] = mapped_column(Boolean, default=True)  # Add to queue
    can_control_printer: Mapped[bool] = mapped_column(Boolean, default=False)  # Start/stop/cancel
    can_read_status: Mapped[bool] = mapped_column(Boolean, default=True)  # Query status
    # Gates the key for cloud-token-backed endpoints (slice + slicer-presets,
    # #1182). Default False so legacy keys never silently spend the owner's
    # cloud token; flipping to True at create / update time is rejected for
    # ownerless keys (would have nothing to spend).
    can_access_cloud: Mapped[bool] = mapped_column(Boolean, default=False)
    # MCP is a distinct, explicit opt-in. Existing read-status keys must not
    # acquire a new transport (or log access) during an upgrade.
    can_access_mcp: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    can_read_mcp_logs: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Personal data over MCP (customer contacts, private customers, recipients) is its own
    # opt-in on top of the owner's screen right (m283, spec mcp-reports).
    can_read_mcp_personal: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # A camera picture over MCP leaves for the assistant's provider: its own opt-in too (m324).
    can_read_mcp_camera: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Narrowly-scoped opt-in for ``POST /settings/electricity-price`` so
    # Home-Assistant dynamic-tariff integrations can update
    # ``energy_cost_per_kwh`` via API key. Does NOT grant general
    # ``SETTINGS_UPDATE`` — full PATCH /settings remains denied for API
    # keys because it can rewrite SMTP / LDAP / MQTT credentials.
    # Default False so existing keys never silently gain settings-write
    # capability on upgrade. Upstream Bambuddy #1356 / commit ae29a7dc.
    can_update_energy_cost: Mapped[bool] = mapped_column(Boolean, default=False)
    # Send messages to the farm's people as an external app (m252, spec external-app-messages-spec),
    # and set the count on the sidebar links pointing at the app (PUT /external-links/badge, m267).
    # Off by default: no existing key starts speaking for itself on upgrade.
    can_send_notifications: Mapped[bool] = mapped_column(Boolean, default=False)
    # File-manager scope (upstream Bambuddy GHSA-r2qv-8222-hqg3 / v0.2.4.5).
    # Gates library upload / rename / delete-own + MakerWorld import. A distinct
    # trust level from queue management, hence its own flag rather than folding
    # into ``can_queue``. Default True mirrors ``can_queue`` so existing
    # "queue-only" keys keep their prior upload+queue workflow after upgrade;
    # the m086 backfill sets it to ``can_queue`` per-row so a hardened
    # read-only key (can_queue=False) does NOT silently gain writes.
    can_manage_library: Mapped[bool] = mapped_column(Boolean, default=True)
    # Inventory write scope (same PR). Covers spool/catalog/forecast writes and
    # the SpoolBuddy-kiosk write endpoints (NFC scan, scale reading) which used
    # INVENTORY_UPDATE as a stand-in under the prior denylist model. Read-only
    # inventory stays under ``can_read_status``. Default True mirrors
    # ``can_queue``; m086 backfills per-row.
    can_manage_inventory: Mapped[bool] = mapped_column(Boolean, default=True)
    # Maintenance write scope (upstream Bambuddy #1832 follow-up). Carves the
    # per-printer maintenance CRUD (log/reset items, edit intervals) + the
    # maintenance-type catalog CRUD out of the admin denylist so HA-style
    # automations can record "cleaned nozzle" via API key without broader
    # printer control. Default True mirrors the other manage_* scopes; the m104
    # backfill sets existing rows to False (these perms were previously
    # DENIED for every key, so no silent scope widening on upgrade).
    can_manage_maintenance: Mapped[bool] = mapped_column(Boolean, default=True)
    # Archive write scope (upstream Bambuddy #1888). Carves ARCHIVES_CREATE /
    # _UPDATE_* / _DELETE_* (NOT purge) out of the admin denylist so automations
    # can prune old prints via API key. OWN + ALL fold into this one scope (keys
    # have no per-row ownership identity). Default True; m104 backfills existing
    # rows to False.
    can_manage_archives: Mapped[bool] = mapped_column(Boolean, default=True)
    # The Workshop's write scope (upstream Bambuddy #1893): every write of orders, the
    # catalog, customers and stock, and filing prints under orders (WS-13 E13, m194) —
    # carved out of the admin denylist so automations can organize prints into orders.
    # Default True; m104 backfills existing rows to False.
    can_manage_projects: Mapped[bool] = mapped_column(Boolean, default=True)
    # Direct-to-device label printing: poll for work and queue a label.
    # ⚠️ Defaults **False**, unlike the can_manage_* columns above. Those split a
    # capability keys already had, so m104 backfilling silence to False would
    # have taken something away; this one is new, so nobody loses anything by
    # not being granted it. It is deliberately narrow — a bridge key sits on a
    # desktop somewhere and must not reach the library or the inventory.
    can_print_labels: Mapped[bool] = mapped_column(Boolean, default=False)

    # Optional scope limits
    printer_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)  # null = all printers

    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_used: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # Optional expiry

    @validates("created_at", "last_used", "expires_at", "retired_at")
    def _utc_datetime(self, _name, value):
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value is not None and value.tzinfo else value
