from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.app.schemas.archive import PaginationMeta
from backend.app.schemas.not_null import IgnoresNullForRequiredColumns
from backend.app.services.table_export import TableExportOptions


def naive_utc(value: datetime | None) -> datetime | None:
    """A moment the way the spool's naive ``DateTime`` columns hold it: UTC.

    A browser sends local time with its offset; dropping the offset without
    converting would move the stored moment by that offset.
    """
    if value is not None and value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def normalize_material_number(value: Any) -> Any:
    """A material number is trimmed text, and a blank one is no number."""
    if isinstance(value, str):
        return value.strip() or None
    return value


class SpoolBase(BaseModel):
    material: str = Field(..., min_length=1, max_length=50)
    subtype: str | None = None
    color_name: str | None = None
    rgba: str | None = Field(None, pattern=r"^[0-9A-Fa-f]{8}$")
    brand: str | None = None
    label_weight: int = 1000
    core_weight: int = 250
    core_weight_catalog_id: int | None = None
    weight_used: float = 0
    # Anchor for the resettable "Total Consumed" display. The Inventory
    # page shows ``max(0, weight_used - weight_used_baseline)``; the
    # per-spool / bulk "Reset usage to 0" action sets ``baseline =
    # weight_used`` so the counter zeroes without touching remaining
    # (#1390, m075).
    weight_used_baseline: float = 0
    slicer_filament: str | None = None
    slicer_filament_name: str | None = None
    # Family link (spec A §5.1) — the catalog identity the spool is tied to
    # ("GFG99" / "P122e532"); the family picker sets this.
    filament_family_id: str | None = Field(default=None, max_length=50)
    nozzle_temp_min: int | None = None
    nozzle_temp_max: int | None = None
    note: str | None = None
    tag_uid: str | None = None
    tray_uuid: str | None = None
    data_origin: str | None = None
    tag_type: str | None = None
    cost_per_kg: float | None = Field(default=None, ge=0)
    purchase_date: datetime | None = None
    filament_diameter: str = Field(default="1.75", pattern=r"^(1\.75|2\.85)$")
    # ``gt=0`` — 0 is explicitly forbidden per the UI contract (treat "no
    # lot number" as NULL instead of zero).
    lot: int | None = Field(default=None, gt=0)
    weight_locked: bool = False
    last_scale_weight: int | None = None
    last_weighed_at: datetime | None = None
    # B.1 — multi-colour gradient stops (comma-separated 6/8-char hex
    # tokens, max 8) and visual effect overlay.
    extra_colors: str | None = Field(default=None, max_length=255)
    effect_type: str | None = Field(default=None, max_length=20)
    # B.8 — free-text category + per-spool low-stock threshold override (%).
    category: str | None = Field(default=None, max_length=50)
    low_stock_threshold_pct: int | None = Field(default=None, ge=1, le=99)
    # Free-text storage location ("Drybox #1", "Top shelf"), distinct from
    # ``location`` (AMS slot assignment). Column has lived on the ORM since
    # the inventory rework but was missing from this schema, so PATCH
    # writes were silently dropped by Pydantic and GET responses left the
    # field out — upstream Bambuddy #1291.
    storage_location: str | None = Field(default=None, max_length=255)
    location_id: int | None = Field(default=None, gt=0)
    purchase_location: str | None = Field(default=None, max_length=255)
    # The operator's article code for the filament; trimmed, blank = none.
    material_number: str | None = Field(default=None, max_length=64)

    _material_number = field_validator("material_number", mode="before")(normalize_material_number)


class SpoolCreate(SpoolBase):
    # Bounded on the way IN only (SpoolResponse shares the base and must still
    # serialise an old stored value): a negative used weight makes remaining
    # exceed the label and feeds the stock forecast (upstream f7bd06641).
    weight_used: float = Field(default=0, ge=0)


class SpoolBulkCreate(BaseModel):
    spool: SpoolCreate
    quantity: int = Field(default=1, ge=1, le=100)
    # When set, overwrites ``spool.lot`` with 1..N for each generated row
    # so a purchase bundle gets sequential lot numbers in one submit.
    auto_increment_lot: bool = False


class SpoolUpdate(IgnoresNullForRequiredColumns):
    __orm_table__ = "spool"

    material: str | None = None
    subtype: str | None = None
    color_name: str | None = None
    rgba: str | None = Field(None, pattern=r"^[0-9A-Fa-f]{8}$")
    brand: str | None = None
    label_weight: int | None = None
    core_weight: int | None = None
    core_weight_catalog_id: int | None = None
    weight_used: float | None = Field(default=None, ge=0)
    weight_used_baseline: float | None = None  # PATCH-able for "Reset usage to 0" parity (#1390)
    slicer_filament: str | None = None
    slicer_filament_name: str | None = None
    filament_family_id: str | None = Field(default=None, max_length=50)
    nozzle_temp_min: int | None = None
    nozzle_temp_max: int | None = None
    note: str | None = None
    tag_uid: str | None = None
    tray_uuid: str | None = None
    data_origin: str | None = None
    tag_type: str | None = None
    cost_per_kg: float | None = Field(default=None, ge=0)
    purchase_date: datetime | None = None
    filament_diameter: str | None = Field(default=None, pattern=r"^(1\.75|2\.85)$")
    lot: int | None = Field(default=None, gt=0)
    weight_locked: bool | None = None
    extra_colors: str | None = Field(default=None, max_length=255)
    effect_type: str | None = Field(default=None, max_length=20)
    category: str | None = Field(default=None, max_length=50)
    low_stock_threshold_pct: int | None = Field(default=None, ge=1, le=99)
    storage_location: str | None = Field(default=None, max_length=255)
    location_id: int | None = Field(default=None, gt=0)
    purchase_location: str | None = Field(default=None, max_length=255)
    material_number: str | None = Field(default=None, max_length=64)
    # Set by hand for a spool dried outside an AMS; null clears it. Not on
    # SpoolCreate: a new or duplicated spool starts with no drying record.
    last_dried_at: datetime | None = None

    @field_validator("last_dried_at")
    @classmethod
    def _last_dried_at_in_utc(cls, value: datetime | None) -> datetime | None:
        return naive_utc(value)

    _material_number = field_validator("material_number", mode="before")(normalize_material_number)


class SpoolBulkIds(BaseModel):
    """Target spools for a bulk action that carries no other payload.

    ``min_length=1`` on purpose: an empty list would otherwise be a silent
    no-op that still returns 200, and the UI would report "0 archived" as a
    success rather than surfacing that nothing was selected.
    """

    spool_ids: list[int] = Field(min_length=1)


class SpoolBulkUpdate(BaseModel):
    """Apply a partial field set to many spools at once.

    ``fields`` carries only the columns the user chose to change (the route
    reads them with ``exclude_unset``). Usage / identity columns are stripped
    server-side regardless of what's sent — bulk edit must never touch consumed
    weight or copy an RFID UID across physical spools.
    """

    spool_ids: list[int] = Field(min_length=1)
    fields: SpoolUpdate


class SpoolKProfileBase(BaseModel):
    """Wire shape for the PA tab — frontend posts (printer_id, extruder,
    nozzle_diameter, k_value, name, cali_idx, setting_id) and the backend
    resolves cali_idx → find-or-create a ``filament_calibration`` row, then
    creates the link row. This shape is unchanged for backwards compat with
    the existing UI; the data is sourced from the printer's live K-profile
    list (``extrusion_cali_get``) at fill time."""

    printer_id: int
    extruder: int = 0
    nozzle_diameter: str = "0.4"
    nozzle_type: str | None = None
    k_value: float
    name: str | None = None
    cali_idx: int | None = None
    setting_id: str | None = None


class SpoolKProfileResponse(BaseModel):
    """Response shape for the PA tab — same fields as the input, plus link
    bookkeeping. The link row stores only ``filament_calibration_id`` after
    m064; this validator pulls k_value/name/etc. off the joined cache row
    so every existing caller building this from ORM (`from_attributes`) keeps
    working unchanged."""

    id: int
    spool_id: int
    printer_id: int
    extruder: int = 0
    nozzle_diameter: str = "0.4"
    nozzle_type: str | None = None
    k_value: float | None = None
    name: str | None = None
    cali_idx: int | None = None
    setting_id: str | None = None
    auto_linked: bool = False
    created_at: datetime

    class Config:
        from_attributes = True

    @model_validator(mode="before")
    @classmethod
    def _enrich_from_link(cls, data: Any) -> Any:
        # Only enrich ORM-row inputs (from_attributes path). Dict / Pydantic
        # objects coming over the wire are already fully shaped.
        if isinstance(data, dict):
            return data
        fc = getattr(data, "filament_calibration", None)
        if fc is None:
            return data
        # Build a dict that pydantic will validate. Pull link-side fields
        # first, then layer filament_calibration values on top.
        return {
            "id": getattr(data, "id", None),
            "spool_id": getattr(data, "spool_id", None) or getattr(data, "spoolman_spool_id", None),
            "printer_id": getattr(data, "printer_id", None),
            "extruder": getattr(data, "extruder", 0),
            "auto_linked": getattr(data, "auto_linked", False),
            "created_at": getattr(data, "created_at", None),
            "nozzle_diameter": str(fc.nozzle_diameter) if fc.nozzle_diameter is not None else "0.4",
            "nozzle_type": fc.nozzle_volume_type,
            "k_value": fc.pa_k_value if fc.pa_k_value is not None else fc.flow_ratio,
            "name": fc.name,
            "cali_idx": fc.cali_idx,
            "setting_id": fc.filament_setting_id,
        }


class SpoolResponse(SpoolBase):
    id: int
    # rgba is intentionally unconstrained on the response side: the write paths
    # (SpoolCreate, SpoolUpdate) enforce the 8-char hex pattern, but legacy
    # rows or data sourced from AMS firmware / backups may carry malformed
    # values. A single bad row must not 500 the entire inventory list endpoint
    # (upstream #1055).
    rgba: str | None = None
    added_full: bool | None = None
    last_used: datetime | None = None
    # Last drying. Only the date is writable, through SpoolUpdate.
    last_dried_at: datetime | None = None
    last_dried_temp: int | None = None
    last_dried_hours: float | None = None
    encode_time: datetime | None = None
    tag_uid: str | None = None
    tray_uuid: str | None = None
    data_origin: str | None = None
    tag_type: str | None = None
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    k_profiles: list[SpoolKProfileResponse] = []

    class Config:
        from_attributes = True


class SpoolListItem(BaseModel):
    """Slim list-row projection for ``GET /inventory/spools`` in paged mode
    (server-driven list, task 1, 2026-08-29) — ``SpoolResponse`` minus
    ``k_profiles``, plus ``k_profile_count``.

    ``k_profiles`` is dropped rather than kept because it's the one field on
    ``SpoolResponse`` that grows unboundedly with a spool's calibration
    history and is loaded via its own eager-load — the same reasoning
    ``FileListResponse`` (library's list-row projection) already applies to
    library files. ``k_profile_count`` replaces it because
    ``InventoryPage.tsx``'s ``pa_k`` column DOES read ``k_profiles`` off list
    rows (a "K" badge when non-empty — checked directly, not assumed, per
    Step 1) — a scalar count is enough for that badge.

    ⚠️ It is NOT enough for every list-row consumer, though: the cards-view
    ``SpoolCard`` component (``InventoryPage.tsx``) renders each profile's
    name/nozzle/K-value/auto-linked flag as its own chip — that needs the
    full per-profile array. Task 4 (2026-08-29) closed that gap with the
    ``include_k_profiles=true`` OPT-IN on the paged route: the ``k_profiles``
    field below stays ``None`` — JSON ``null``, so the client can tell "not
    requested" (``null``/absent) from "requested, empty" (``[]``) — unless
    the request asks for it, which the page does only in cards view.
    The rows are already eager-loaded by ``list_spools`` either way, so the
    opt-in costs serialization only; the alternative (a per-spool detail
    fetch per rendered card) is exactly the N+1 pattern the archives
    folder-badge cut deleted.

    Always constructed via explicit kwargs (route-level helper), never
    ``model_validate(spool)`` — ``k_profile_count`` has no matching ORM
    attribute for ``from_attributes`` to pick up automatically (same
    resolution ``FileListResponse``'s callers use).
    """

    id: int
    material: str
    subtype: str | None = None
    color_name: str | None = None
    rgba: str | None = None
    brand: str | None = None
    label_weight: int = 1000
    core_weight: int = 250
    core_weight_catalog_id: int | None = None
    weight_used: float = 0
    weight_used_baseline: float = 0
    slicer_filament: str | None = None
    slicer_filament_name: str | None = None
    filament_family_id: str | None = None
    nozzle_temp_min: int | None = None
    nozzle_temp_max: int | None = None
    note: str | None = None
    added_full: bool | None = None
    tag_uid: str | None = None
    tray_uuid: str | None = None
    data_origin: str | None = None
    tag_type: str | None = None
    cost_per_kg: float | None = None
    purchase_date: datetime | None = None
    last_used: datetime | None = None
    last_dried_at: datetime | None = None
    last_dried_temp: int | None = None
    last_dried_hours: float | None = None
    encode_time: datetime | None = None
    filament_diameter: str = "1.75"
    lot: int | None = None
    weight_locked: bool = False
    last_scale_weight: int | None = None
    last_weighed_at: datetime | None = None
    extra_colors: str | None = None
    effect_type: str | None = None
    category: str | None = None
    low_stock_threshold_pct: int | None = None
    storage_location: str | None = None
    location_id: int | None = None
    purchase_location: str | None = None
    material_number: str | None = None
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    k_profile_count: int = 0
    # None (JSON null) unless the request sent ``include_k_profiles=true`` —
    # see the docstring's opt-in paragraph. Never default to ``[]``: the
    # client distinguishes "not requested" (null) from "no profiles" ([]).
    k_profiles: list[SpoolKProfileResponse] | None = None

    class Config:
        from_attributes = True


class SpoolListPage(BaseModel):
    """Paginated envelope for ``GET /inventory/spools`` (task 1, 2026-08-29
    server-driven lists) — returned only when the request carries ``page``.

    Mirrors ``LibraryFileListPage`` / ``PaginatedArchiveResponse``'s ``meta``
    (same ``PaginationMeta`` field names: total/current_page/per_page/
    last_page) so every server-driven list reads the same way on the
    frontend; the item container is named ``items`` here, same as library's.
    Omitting ``page`` entirely still returns the legacy flat
    ``list[SpoolResponse]`` (full shape, ``k_profiles`` included) — this model
    never appears in that path.
    """

    items: list[SpoolListItem]
    meta: PaginationMeta


class SpoolPickerMiss(BaseModel):
    """Why ``#<id>`` found nothing in the slot-assignment picker.

    ``not_found`` · ``archived`` · ``other_slot`` (with the slot that holds it) ·
    ``this_slot`` (it is the spool being replaced). The frontend words it."""

    reason: Literal["not_found", "archived", "other_slot", "this_slot"]
    spool_id: int
    printer_id: int | None = None
    printer_name: str | None = None
    ams_id: int | None = None
    tray_id: int | None = None


class SpoolPickerPage(SpoolListPage):
    """The picker's page: a spool list, plus the reason for an exact-id miss."""

    miss: SpoolPickerMiss | None = None


class InventoryMaterialStat(BaseModel):
    """One chip of the stats bar's "By material" card — live spools only.

    ``material`` is never blank: a falsy stored value becomes ``"Unknown"``,
    the client memo's own ``s.material || 'Unknown'``.
    """

    material: str
    count: int
    remaining_g: float


class InventoryColorStat(BaseModel):
    """What is left of one material, subtype, stored colour and brand – live spools only.

    The colour is as stored: its display name comes from the colour catalogue, which the
    page holds, and the page adds up the rows that show one name.
    """

    material: str
    subtype: str | None
    brand: str | None
    color_name: str | None
    rgba: str | None
    extra_colors: str | None
    effect_type: str | None
    count: int
    remaining_g: float


class InventoryStatsResponse(BaseModel):
    """``GET /inventory/stats`` — the five stat cards, aggregated in SQL
    (task 5, 2026-08-29 forecast-server-side).

    Replaces the page's last full-table ``all=true`` fetch. The scopes differ
    per field on purpose, exactly as the client memo had them:

    * ``total_spools`` counts EVERY row, archived included. Not a card — it is
      what the "Reset all usage" control needs (its visibility gate and the
      count in its confirmation), the second consumer that fetch served.
    * ``active_spools`` / ``total_weight_g`` / ``by_material`` /
      ``low_stock_count`` are live spools only (archived stock is not stock).
    * ``total_consumed_g`` spans every row: an archived spool's past
      consumption is real history (#1390 follow-up).
    """

    total_spools: int
    active_spools: int
    total_weight_g: float
    total_consumed_g: float
    by_material: list[InventoryMaterialStat]
    low_stock_count: int


class SpoolAssignmentCreate(BaseModel):
    spool_id: int
    label_key: str | None = Field(None, pattern=r"^[a-f0-9]{32}$")
    printer_id: int
    ams_id: int
    tray_id: int
    # The human answered the mid-pause prompt with "this is a replacement":
    # journal a manual runout boundary so the print's usage splits at the
    # current layer. Refused (409) unless the printer is PAUSED mid-print.
    # False = plain assignment (wrong-link correction semantics).
    mid_print_replacement: bool = False


class PresetNozzleRangeResponse(BaseModel):
    """The nozzle temperature range a spool's filament preset carries (upstream #3769).

    All three are ``None`` when the filament is unknown, states no range, or its
    presets disagree (see ``services/preset_nozzle_range``). ``source`` says
    where it came from: the bundled catalogue, a cloud preset mirror or a local
    preset.
    """

    nozzle_temp_min: int | None = None
    nozzle_temp_max: int | None = None
    source: Literal["system", "cloud", "local"] | None = None


class SpoolAssignmentResponse(BaseModel):
    id: int
    spool_id: int
    printer_id: int
    printer_name: str | None = None
    ams_id: int
    tray_id: int
    fingerprint_color: str | None = None
    fingerprint_type: str | None = None
    created_at: datetime
    spool: SpoolResponse | None = None
    configured: bool = False
    # True when the target slot was empty at assign time so MQTT was deferred.
    # `on_ams_change` replays the configuration when filament is later inserted.
    # Bambu firmware silently drops ams_filament_setting / extrusion_cali_sel
    # for unloaded slots (no filament context for cali_idx to attach to), so
    # pre-load assignment must skip the publish and arm a replay.
    pending_config: bool = False
    # The printer was not connected: nothing was sent, and the slot is configured
    # on its first AMS report once it is back (upstream #3771). pending_config is
    # True with it.
    printer_offline: bool = False
    # A code when the slot was told a generic profile INSTEAD of the filament
    # the spool names (``family_unresolved`` / ``user_preset_unsupported``);
    # None when it was configured as itself. The UI words it — the fallback
    # used to be silent, and the slicer then saw a Generic the operator had
    # never picked.
    slot_degraded: str | None = None
    # The spool this assignment displaced on the slot (spec 2026-09-13 §3.3);
    # None on a first assignment and on an idempotent re-assign of the same
    # spool. Assigning over an occupied slot has always replaced it — this only
    # reports the fact, so the UI can offer Replace without an unassign first.
    replaced_spool_id: int | None = None
    ams_label: str | None = None  # User-defined friendly name for the AMS unit

    class Config:
        from_attributes = True


class SpoolExportRequest(TableExportOptions):
    """A spool export: the inventory list's filters, then the file's format.

    The fields are ``GET /inventory/spools``' filter parameters under the same
    names (``inventory_service.build_spool_filters``), so the export holds what
    the table shows — every matching spool, never one page of them.
    """

    model_config = ConfigDict(extra="ignore")

    archived: Literal["active", "archived"] = "active"
    usage: Literal["used", "new", "lowstock"] | None = None
    material: str | None = None
    brand: str | None = None
    colors: list[str] = Field(default_factory=list)
    color_rgbas: list[str] = Field(default_factory=list)
    category: str | None = None
    material_number: str | None = None
    catalog_id: int | None = None
    location_id: str | None = Field(None, pattern=r"^(__none__|\d+)$")
    stock: Literal["stock", "configured"] | None = None
    assigned: Literal["assigned", "unassigned"] | None = None
    q: str | None = None
