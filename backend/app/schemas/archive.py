from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.app.schemas.calibration_mode import CalibrationMode
from backend.app.schemas.filament_routing import FilamentRoutingChoices
from backend.app.schemas.not_null import IgnoresNullForRequiredColumns
from backend.app.schemas.timelapse import TimelapseStorage
from backend.app.services.archive_list_query import ArchiveListFilters
from backend.app.services.table_export import TableExportOptions

# One entry of ``applied_patches``: a plain identifier ("mesh_mode_fast_check_off") or a descriptor object
# ({"name": "gcode_injection", "plate_id": N}), kept exactly as the dispatch wrote it (issue #97).
AppliedPatch = str | dict[str, Any]


class WearRowOut(BaseModel):
    """What one print wore of one accessory or part (m318): units in its basis and their money
    (None = no valuation, never 0). The subject is named by its snapshot as well as its id."""

    instance_id: int | None
    subject_code: str
    subject_name: str
    subject_serial: str | None
    basis: str
    units: float
    amount: float | None
    rate: float | None
    restored: bool


class ArchivePartRow(BaseModel):
    """One canonical part on the printed plate (m158)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    name_key: str
    quantity: int
    defective: int

    @classmethod
    def from_row(cls, row: object) -> "ArchivePartRow":
        """The wire shape of one ``print_archive_parts`` row.

        Named rather than spelled out per call site: three surfaces render the
        same five fields, and a field added to the row has to reach all of them
        or one screen silently stops showing it.
        """
        return cls.model_validate(row)


class ArchivePartDefective(BaseModel):
    """Per-part defect write: row id + new absolute value (not a delta)."""

    id: int
    defective: int = Field(ge=0)


class ArchiveBase(BaseModel):
    print_name: str | None = None
    is_favorite: bool | None = None
    tags: str | None = None
    notes: str | None = None
    cost: float | None = None
    failure_reason: str | None = None
    # Verbose diagnostic text for failures (HMS code / what happened) — the
    # editable twin of the short ``failure_reason`` cause code.
    error_message: str | None = None
    quantity: int | None = None  # Number of items printed
    defective_count: int | None = None  # How many of them were scrap
    # User-defined link (Printables, Thingiverse, etc.)
    external_url: str | None = None


#: The statuses the backend itself writes (WS-13 E13 O09). The legacy ``archived`` is no longer
#: produced anywhere. An update body may NAME any of them — a client that sends a print back as it
#: read it changes nothing — but the route lets a hand edit CHANGE the status only between the
#: terminal ones: ``printing`` belongs to the live print, both as a target and as a start.
ArchiveStatus = Literal["printing", "completed", "failed", "aborted", "cancelled", "stopped"]

#: What a hand edit may set (``HAND_SET_STATUSES`` in the route's refusal, the dialog's options).
HAND_SET_STATUSES = frozenset({"completed", "failed", "aborted", "cancelled", "stopped"})

#: The ceiling on a typed cost. It feeds order totals and statistics, so it is bounded like the grams
#: beside it: never negative, never NaN / Infinity (which no response could carry afterwards), and
#: far past what one print can cost in any currency we show.
MAX_ARCHIVE_COST = 1_000_000


class ArchiveUpdate(IgnoresNullForRequiredColumns, ArchiveBase):
    __orm_table__ = "print_archives"
    __keeps_null__ = frozenset({"status"})  # refused below: a print always has a status

    # Bounded where it is written, not on the base the responses share: it feeds
    # order totals, and a negative would subtract from them (upstream 30e530a8).
    # 0 is legal; a ruined plate is still recorded as defects here.
    quantity: int | None = Field(None, ge=0, le=10_000)
    cost: float | None = Field(None, ge=0, le=MAX_ARCHIVE_COST, allow_inf_nan=False)
    # NOT editable: the printer is a fact of the run, not operator metadata. Still named here so
    # the route can tell a client that sends the print back as it read it (accepted, nothing
    # written) from one that asks for another printer (422).
    printer_id: int | None = None
    project_id: int | None = None
    # The order line this print is for; validated against ``project_id``.
    project_line_id: int | None = None
    # Allow changing status (e.g., clearing failed flag) — within the closed set; an explicit
    # null is refused below (the column is NOT NULL).
    status: ArchiveStatus | None = None
    # Per-part defect write (m158). Not a column on PrintArchive — the route
    # applies it to PrintArchivePart rows and derives defective_count from
    # them; it must never reach the generic setattr loop.
    parts_defective: list[ArchivePartDefective] | None = None
    # Typed by hand, above all for a print whose 3MF never arrived: nothing
    # else can supply the figure afterwards — a rescan needs the file (audit D6
    # part 2, upstream d227d422). The ARCHIVE's figure only: statistics, cost
    # and order metrics read it, and no spool is ever debited from it. Bounded
    # because it feeds those totals: a negative would subtract, and 100 kg is
    # far past any single print.
    filament_used_grams: float | None = Field(None, ge=0, le=100_000)

    @model_validator(mode="after")
    def _status_is_never_null(self):
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("status cannot be null")
        return self


class ArchiveDuplicate(BaseModel):
    """Reference to a duplicate archive."""

    id: int
    print_name: str | None
    created_at: datetime | None
    match_type: str  # "exact" (hash match) or "similar" (name match)


class ArchiveResponse(BaseModel):
    end_time_source: Literal["slicer_estimate"] | None = None
    id: int
    printer_id: int | None
    project_id: int | None = None
    project_line_id: int | None = None
    project_name: str | None = None  # Included for convenience
    # The order's status: a reprint inherits the order only while it is open (WS-13 E13 ARC-08).
    project_status: str | None = None
    # The order's colour for the archive's label — no order list is read for it (WS-13 E13 ARC-01).
    project_color: str | None = None
    # The library file this print was dispatched from (m014). The archive UI
    # links a print card back to the file's print history via ?file=<id>.
    library_file_id: int | None = None
    filename: str
    file_path: str
    file_size: int
    content_hash: str | None
    # Hash of the UNPATCHED source (library file or prior archive) for
    # BamDude-dispatched prints; NULL for external prints.
    source_content_hash: str | None = None
    # JSON array of the patches applied before upload — identifiers and descriptor objects (informational).
    applied_patches: list[AppliedPatch] | None = None
    # The preheat's max wait ran out before its targets and the print went anyway (upstream #3839):
    # kind "max_wait", waited_seconds, bed / bed_target, chamber / chamber_target.
    preheat_note: dict | None = None
    # Effective hash for dedup queries: source_content_hash or content_hash.
    # Computed at response time in the route; frontend groups by this.
    effective_hash: str | None = None
    thumbnail_path: str | None
    timelapse_path: str | None
    source_3mf_path: str | None = None  # Original project 3MF from slicer
    f3d_path: str | None = None  # Fusion 360 design file

    # Duplicate detection
    duplicates: list[ArchiveDuplicate] | None = None
    duplicate_count: int = 0  # Quick count for list views
    duplicate_sequence: int = 0  # 0 = original, 1+ = nth duplicate
    original_archive_id: int | None = None  # ID of the first/original archive

    # Object count, from ``extra_data.printable_objects``. None means "no object
    # metadata", which is not the same as zero objects.
    object_count: int | None = None

    # gcode_label_objects AND exclude_object — badge in the archive list, and
    # the preview banner explains what it means. Denormalised column (m114).
    # ⚠️ Both fields are filled by ``archives.archive_to_response``, which
    # answers with a dict — ``from_attributes`` never sees the model, so a field
    # that builder does not set is this default on every response, for ever.
    skip_objects_supported: bool = False

    print_name: str | None
    print_time_seconds: int | None  # Estimated time from slicer
    actual_time_seconds: int | None = None  # Computed from started_at/completed_at
    # Percentage: 100 = perfect, >100 = faster than estimated
    time_accuracy: float | None = None
    filament_used_grams: float | None
    filament_type: str | None
    filament_color: str | None
    layer_height: float | None
    total_layers: int | None = None
    nozzle_diameter: float | None
    bed_temperature: int | None
    bed_type: str | None = None  # e.g. "Cool Plate", "Textured PEI Plate" (from 3MF curr_bed_type)
    nozzle_temperature: int | None

    sliced_for_model: str | None = None  # Printer model this file was sliced for

    # Which plate of the source 3MF was actually sent to the printer
    # (m038). Frontend uses this to drive per-plate previews and to label
    # the archive with its real plate number rather than guessing from
    # the print_name suffix.
    plate_index: int | None = None

    status: str
    started_at: datetime | None
    completed_at: datetime | None

    extra_data: dict | None

    makerworld_url: str | None
    designer: str | None
    # User-defined link (Printables, Thingiverse, etc.)
    external_url: str | None = None

    is_favorite: bool
    tags: str | None
    notes: str | None
    cost: float | None
    # True while the print still runs: ``cost`` is then the placeholder written at its start (grams at the
    # default filament rate), which completion replaces with what the spools that fed it cost.
    cost_is_estimate: bool = False
    # True for a print that did not finish and whose filament was never measured (no usage row in
    # either ledger): ``cost`` and the grams are then the WHOLE plate's, not what this run used.
    # Filled by the list and the detail reads only — the other routes that answer an archive do
    # not ask the ledgers and leave it False.
    cost_is_full_print: bool = False
    # Only in the answer to an edit: the status was changed by hand, but the free-stock shelf
    # could not follow on some part (those parts were already used) and needs a manual correction.
    stock_not_followed: bool = False
    # Only in the answer to an edit: of the parts just called defective, those the print's order had received
    # or given to free stock already. They are written off there, by hand.
    defects_already_used: int = 0
    photos: list | None
    failure_reason: str | None
    quantity: int = 1  # Number of items printed
    # Scrap out of that plate. Shown beside ``object_count`` in the archive card
    # and list; never subtracted from any total (see models/archive.py).
    defective_count: int = 0
    # When somebody looked at what came off the plate (a defects write, or the explicit
    # «no defects» mark) — not a verdict; and whether this completed print still waits
    # for that look (``archive_outcome.is_unchecked``).
    outcome_checked_at: datetime | None = None
    outcome_unchecked: bool = False
    # Per-part rows (m158). DETAIL responses only — list_archives never loads
    # them, to avoid an N+1 per page of archives.
    parts: list[ArchivePartRow] = []

    # Energy tracking
    energy_kwh: float | None = None
    energy_cost: float | None = None
    # Wear charged to this run and the printer's rate per hour applied; None = no figure, never 0.
    wear_cost: float | None = None
    wear_rate: float | None = None
    # The printer's counter hours it was charged for, and how much of the figure (over how many of
    # those hours) is depreciation; the rest is at ``wear_rate`` (spec printer-depreciation).
    wear_hours: float | None = None
    wear_depreciation: float | None = None
    wear_depreciation_hours: float | None = None
    # m318: ``wear_cost`` is the print's TOTAL; the printer's part, whether the measured end was
    # recorded, and -- on the detail view -- the accessories' and parts' rows (spec equipment-wear §5).
    wear_printer_cost: float | None = None
    wear_stamped: bool = False
    wear_rows: list[WearRowOut] = []
    # How many rows it has, on every view: a print with rows and no money still opens them.
    wear_rows_count: int = 0
    # What that figure is (spec plug-meter-watchdog W11, ``meter_watch.energy_wire_fields``):
    # measured / approximate / estimated / unavailable, or None when there is no energy at all.
    energy_status: str | None = None
    # The share of an estimated window the power history covered, 0..1.
    energy_coverage: float | None = None
    # meter_stalled for an estimate; why for an unavailable figure.
    energy_reason: str | None = None
    # The one figure the archive shows: filament + energy + wear, the parts that are known; None when
    # none is, never 0. ``total_cost_is_estimate``: it is not exact yet («≈») – see services/archive_total_cost.
    total_cost: float | None = None
    total_cost_is_estimate: bool = False

    # Swap mode. ``swap_compatible`` keeps its old meaning; ``swap_compatibility_known``
    # says whether that False is a declaration or the unknown's (spec r4 §9). Both
    # come from the reader, and the second one has no default on purpose.
    swap_compatible: bool = False
    swap_compatibility_known: bool
    # The SOURCE pair a future reprint reads -- an operator's declaration first -- apart from the executed run's
    # pair above, with that declaration's metadata (swap-source-declaration spec r3 §7). No default either.
    source_swap_compatible: bool = False
    source_swap_compatibility_known: bool
    source_swap_declaration: dict | None = None
    # True iff the archive's 3MF has 2+ plates (extracted at archive_print()
    # / m023 backfill). Frontend uses this to gate gallery rendering.
    is_multi_plate: bool = False

    # Queue attribution (m019). For archives dispatched from a queue item or
    # batch, these tie the archive back to its origin row. External /
    # direct-dispatch archives still get ``queue_id`` (the printer's default
    # queue) but no ``batch_id``.
    queue_id: int | None = None
    batch_id: str | None = None
    # True when the AutoQueueScheduler dispatched this print. The source
    # auto_queue_items row is gone once the print finished, so this flag
    # is what the auto-queue stats view counts on.
    from_auto_queue: bool = False
    # Verbose diagnostic text for failures — the "hover to see why" twin of
    # ``failure_reason`` (short cause code).
    error_message: str | None = None

    created_at: datetime | None

    # User tracking (Issue #206)
    created_by_id: int | None = None
    created_by_username: str | None = None

    @model_validator(mode="after")
    def compute_object_count(self) -> "ArchiveResponse":
        """Compute object_count + is_multi_plate from extra_data when not set.

        Both fields live in ``extra_data`` JSON (populated at archive_print
        / m023 backfill); these defaults make the API response usable
        without forcing every reader to dig into the JSON itself.
        """
        marker = self.extra_data.get("operator_recovery_end") if isinstance(self.extra_data, dict) else None
        if (
            isinstance(marker, dict)
            and type(marker.get("version")) is int
            and marker.get("version") == 1
            and marker.get("source") == "slicer_estimate"
        ):
            self.end_time_source = "slicer_estimate"
        if self.object_count is None and self.extra_data:
            printable_objects = self.extra_data.get("printable_objects")
            if printable_objects and isinstance(printable_objects, dict):
                self.object_count = len(printable_objects)
        if not self.is_multi_plate and self.extra_data:
            self.is_multi_plate = bool(self.extra_data.get("is_multi_plate"))
        return self

    class Config:
        from_attributes = True


class PaginationMeta(BaseModel):
    """Pagination metadata returned alongside paginated results."""

    total: int
    current_page: int
    per_page: int
    last_page: int


class PaginatedArchiveResponse(BaseModel):
    """Paginated archive listing with metadata."""

    data: list[ArchiveResponse]
    meta: PaginationMeta


class ArchiveFilterOptions(BaseModel):
    """Available filter values for archive dropdowns."""

    materials: list[str]
    colors: list[str]
    tags: list[str]


class ProjectPageImage(BaseModel):
    """Image embedded in 3MF project page."""

    name: str
    path: str  # Path within 3MF
    url: str  # API URL to fetch image


class ProjectPageResponse(BaseModel):
    """Project page data extracted from 3MF file."""

    # Model info
    title: str | None = None
    description: str | None = None  # HTML content
    designer: str | None = None
    designer_user_id: str | None = None
    license: str | None = None
    copyright: str | None = None
    creation_date: str | None = None
    modification_date: str | None = None
    origin: str | None = None  # "original" or "remix"

    # Profile info
    profile_title: str | None = None
    profile_description: str | None = None
    profile_cover: str | None = None
    profile_user_id: str | None = None
    profile_user_name: str | None = None

    # MakerWorld info
    design_model_id: str | None = None
    design_profile_id: str | None = None
    design_region: str | None = None

    # Images
    model_pictures: list[ProjectPageImage] = []
    profile_pictures: list[ProjectPageImage] = []
    thumbnails: list[ProjectPageImage] = []


class ReprintRequest(FilamentRoutingChoices):
    """Request body for reprinting an archive."""

    # The reprint is filed under the source's order by default — and then asks the
    # Workshop's filing right and an open order (WS-13 E13 ARC-08). ``False`` is the
    # explicit choice, made before sending, to print it without the order.
    keep_order: bool = True

    # Plate selection for multi-plate 3MF files
    # If not specified, auto-detects from file (legacy behavior for single-plate files)
    plate_id: int | None = None
    plate_name: str | None = None

    # AMS slot mapping: list of tray IDs for each filament slot in the 3MF
    # Global tray ID = (ams_id * 4) + slot_id, external = 254
    ams_mapping: list[int] | None = None
    # Which rack position each filament group prints from on an H2C (upstream
    # #1784), as {group_id: 1-based position}. A direct print reaches the
    # dispatcher as job options, not a queue row, so the pick travels here; the
    # dispatcher re-checks it against the live rack. Null = assign them for me.
    nozzle_rack_choice: dict[int, int] | None = None

    # Print options — tri-state calibration (off/auto/on) or legacy bool.
    bed_levelling: CalibrationMode = "on"
    flow_cali: CalibrationMode = "off"
    layer_inspect: bool = False
    timelapse: bool = False
    # Which medium records it — only offered when the machine has both.
    timelapse_storage: TimelapseStorage | None = None
    use_ams: bool = True  # Not exposed in UI, but needed for API
    nozzle_offset_cali: CalibrationMode = "on"  # Dual-nozzle printers only — MQTT-gated (#1682)
    mesh_mode_fast_check: bool = True
    # Opt this reprint into per-model auto-print G-code injection (#1516). When
    # on with quantity > 1, ALL copies queue so every one is injected by the
    # scheduler (the direct first-copy path bypasses injection). No-op unless
    # snippets exist for the target model.
    gcode_injection: bool = False
    execute_swap_macros: bool = True
    swap_macro_events: list[str] | None = None
    selected_macro_ids: list[int] | None = None
    # Batch: first copy dispatches now, remaining (quantity-1) queue up
    quantity: int = 1


class ArchiveExportRequest(TableExportOptions):
    """An archive export: the list's own filters and sort, then the file's format.

    The fields are ``GET /archives/``'s query parameters, under the same names,
    so the export holds what the list shows (``services/archive_list_query``).
    ``fields`` picks the columns (``ExportService.DEFAULT_FIELDS`` when empty).
    """

    model_config = ConfigDict(extra="ignore")

    printer_id: int | None = None
    project_id: int | None = None
    library_file_id: int | None = None
    date_from: date | None = None
    date_to: date | None = None
    search: str | None = None
    collection: str | None = None
    material: str | None = None
    colors: str | None = Field(None, description="Comma-separated color hex values")
    color_mode: str = Field("or", description="'or' or 'and'")
    favorites_only: bool = False
    hide_failed: bool = False
    hide_duplicates: bool = False
    tag: str | None = None
    outcome: str | None = None
    sort_by: str = "date-desc"
    fields: str | None = Field(None, description="Comma-separated field names")

    def list_filters(self) -> ArchiveListFilters:
        return ArchiveListFilters(
            printer_id=self.printer_id,
            project_id=self.project_id,
            library_file_id=self.library_file_id,
            date_from=self.date_from,
            date_to=self.date_to,
            search=self.search,
            collection=self.collection,
            material=self.material,
            colors=tuple(c.strip() for c in (self.colors or "").split(",") if c.strip()),
            color_mode=self.color_mode,
            favorites_only=self.favorites_only,
            hide_failed=self.hide_failed,
            hide_duplicates=self.hide_duplicates,
            tag=self.tag,
            outcome=self.outcome,
        )

    def field_list(self) -> list[str] | None:
        return [f.strip() for f in self.fields.split(",") if f.strip()] if self.fields else None


class ArchiveExportDownload(ArchiveExportRequest):
    """The one-time download door's query: the export, plus the zone its days are cut in."""

    tz: str | None = None
