import ipaddress
import re
import unicodedata
from datetime import datetime
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, computed_field, field_serializer, field_validator, model_validator

from backend.app.schemas.archive import ArchivePartDefective, ArchivePartRow
from backend.app.schemas.auto_stock_spool import AutoStockSpoolPolicy
from backend.app.schemas.not_null import IgnoresNullForRequiredColumns
from backend.app.schemas.plate_detection import PlatePolygon
from backend.app.schemas.printer_location import PrinterLocationOut, reject_legacy_key
from backend.app.schemas.printer_tag import PrinterTagOut
from backend.app.utils.filament_types import routing_filament_type
from backend.app.utils.rgba import normalize_opaque_rgba


class BackupCompatibilityPolicy(BaseModel):
    """The ``backup_compatibility`` namespace of ``Printer.ams_policies``."""

    normalize_color: bool = False
    canonical_color_rgba: str = "000000FF"
    generic_base_material: bool = False

    @field_validator("canonical_color_rgba")
    @classmethod
    def _opaque_rrggbbff(cls, value: str) -> str:
        """Only an opaque colour is a canonical colour.

        The alpha byte is what the firmware compares when it decides whether two
        trays are interchangeable, so a translucent value would emulate a
        profile no spool can ever match — a silent no-op rather than a refusal.

        The predicate itself lives in ``utils/rgba``: the policy reads the same
        shape off a persisted row and CORRECTS it there, and two spellings of
        "is this an opaque colour" is one spelling too many.
        """
        normalized = normalize_opaque_rgba(value)
        if normalized is None:
            raise ValueError("canonical_color_rgba must be an opaque RRGGBBFF colour")
        return normalized


class AmsPolicies(BaseModel):
    """Every persisted AMS policy of a printer, one namespace per key.

    Read off the ORM row, so a namespace a future release adds is simply
    ignored here rather than breaking the response.
    """

    backup_compatibility: BackupCompatibilityPolicy = Field(default_factory=BackupCompatibilityPolicy)
    auto_stock_spool: AutoStockSpoolPolicy = Field(default_factory=AutoStockSpoolPolicy)


class AmsPoliciesPatch(BaseModel):
    """What a PATCH may carry — a namespace left out is left alone, not reset."""

    backup_compatibility: BackupCompatibilityPolicy | None = None
    auto_stock_spool: AutoStockSpoolPolicy | None = None


class BackupCompatibilityApplyRequest(BaseModel):
    """Bulk re-advertise. Preview by default — a real apply must be asked for."""

    dry_run: bool = True


# ---- WLED (N02, upstream #3124): the per-printer preset mapping; ``services/wled.py`` acts on it ----


def _mask_url_login(url: str | None) -> str | None:
    """A stored URL with its login secret masked (upstream ``schemas/printer.py``, N02 A6).

    One URL, not a log line: the login runs to the last ``@`` before the
    first ``/`` after the scheme, whitespace, ``?`` and ``#`` included (when
    in doubt it is masked). The user part up to the first ``:`` survives;
    without a ``:`` the login may be a token and goes whole. Used for the
    stored WLED URL only: input refuses a login, so only a row written
    another way can carry one.
    """
    if not url or "://" not in url:
        return url
    start = url.index("://") + 3
    slash = url.find("/", start)
    end = len(url) if slash == -1 else slash
    if "@" not in url[start:end]:
        return url
    login, host = url[start:end].rsplit("@", 1)
    shown = f"{login.split(':', 1)[0]}:[REDACTED]" if ":" in login else "[REDACTED]"
    return f"{url[:start]}{shown}@{host}{url[end:]}"


class WLEDPresets(BaseModel):
    idle: int | None = Field(default=None, ge=1, le=250)
    prepare: int | None = Field(default=None, ge=1, le=250)
    printing: int | None = Field(default=None, ge=1, le=250)
    paused: int | None = Field(default=None, ge=1, le=250)
    finished: int | None = Field(default=None, ge=1, le=250)
    error: int | None = Field(default=None, ge=1, le=250)
    queue_waiting: int | None = Field(default=None, ge=1, le=250)
    filament_problem: int | None = Field(default=None, ge=1, le=250)
    hms_error: int | None = Field(default=None, ge=1, le=250)
    offline: int | None = Field(default=None, ge=1, le=250)


class WLEDStoredConfig(BaseModel):
    enabled: bool = False
    base_url: str | None = None
    presets: WLEDPresets = Field(default_factory=WLEDPresets)
    finished_timeout_seconds: int | None = Field(default=None, ge=0, le=86400)

    @field_serializer("base_url")
    def _mask_stored_url_login(self, value: str | None) -> str | None:
        return _mask_url_login(value)


class WLEDConfig(WLEDStoredConfig):
    base_url: str | None = Field(default=None, max_length=500)

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().rstrip("/")
        if not normalized:
            return None

        from backend.app.api.routes._url_safety import assert_safe_lan_service_url

        assert_safe_lan_service_url(normalized, label="WLED URL")
        parsed = urlparse(normalized)
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("WLED URL must not include credentials")
        return normalized

    @model_validator(mode="after")
    def _require_base_url_when_enabled(self):
        if self.enabled and not self.base_url:
            raise ValueError("base_url is required when WLED is enabled")
        return self


class WLEDPreset(BaseModel):
    id: int
    name: str


class WLEDPresetListRequest(BaseModel):
    base_url: str = Field(max_length=500)

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        normalized = WLEDConfig._validate_base_url(value)
        if not normalized:
            raise ValueError("base_url is required")
        return normalized


class WLEDPresetTestRequest(WLEDPresetListRequest):
    preset_id: int = Field(ge=1, le=250)


class WLEDConnectionInfo(BaseModel):
    name: str | None = None
    version: str | None = None


class PrinterBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    serial_number: str = Field(..., min_length=1, max_length=50)

    @field_validator("serial_number")
    @classmethod
    def _normalize_serial_number(cls, v: str) -> str:
        """Uppercase and trim the serial number.

        Bambu serial numbers are uppercase alphanumeric, and the MQTT report
        topic ``device/<serial>/report`` is case-sensitive. A serial entered
        in the wrong case (or with stray whitespace) connects and subscribes
        without error but never receives a message — the printer publishes to
        the correctly-cased topic, so every status field stays unknown (#1465).
        Normalising on input makes the subscribed topic always match.
        """
        normalized = v.strip().upper()
        if not normalized:
            raise ValueError("serial_number must not be blank")
        return normalized

    ip_address: str = Field(
        ...,
        max_length=253,
        pattern=r"^(\d{1,3}(\.\d{1,3}){3}|[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?)*)$",
    )
    model: str | None = None
    location_id: int | None = None
    tag_ids: list[int] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _no_legacy_location(cls, values):
        return reject_legacy_key(values, "location", "location_id")

    cleanup_after_print: bool = True
    # Wear cost per printing hour; empty or 0 = off. Applies to prints that end after it was set.
    wear_cost_per_hour: float | None = Field(default=None, ge=0, le=100000)
    mqtt_connection_timeout: int = 0  # seconds; 0 = disabled — see models/printer.py for why that is the default
    external_camera_url: str | None = None
    external_camera_type: str | None = None  # "mjpeg", "rtsp", "snapshot", "usb"
    external_camera_enabled: bool = False
    external_camera_snapshot_url: str | None = None  # Optional single-frame override; upstream #1177
    camera_rotation: int = 0  # 0, 90, 180, 270 degrees
    # Chamber light for the camera: defer to the farm, or decide here (services/camera_light)
    camera_light_auto: Literal["inherit", "on", "off"] = "inherit"
    stagger_interval_minutes: int = 0
    swap_mode_enabled: bool = False
    swap_profile: str | None = None
    require_plate_clear: bool = True


class PrinterCreate(PrinterBase):
    secret_actions: dict[str, Literal["keep", "clear", "replace"]] | None = None
    # access_code lives on the input shapes only — never on the default PrinterResponse.
    # Direct exposure on PRINTERS_READ would let a Viewer connect to the printer's MQTT
    # and bypass RBAC (upstream 9a432f00).
    access_code: str = Field(..., min_length=1, max_length=20)
    # The frontend's ``PrinterCreate`` has carried this field since the policy
    # shipped; without it here a create that sent one was accepted and silently
    # ignored, and the switch came back off. Same shape as the PATCH: the
    # namespace is written whole or not at all (then the column default).
    ams_policies: AmsPoliciesPatch | None = None
    wled_config: WLEDConfig | None = None
    # Its load in the staggered-start groups; empty = the model's number, else the default.
    stagger_load: int | None = Field(default=None, ge=1, le=100_000)
    # Whether AutoQueue may place jobs on it: a fact of the printer's queue, created with the printer, so a
    # printer added to a running farm need not take work at once. Changed later on the queue (PATCH /queues/{id}).
    auto_distribute_eligible: bool = True


class PlateDetectionROI(BaseModel):
    """Region of interest for plate detection (percentages 0.0-1.0)."""

    x: float = Field(..., ge=0.0, le=1.0)  # X start %
    y: float = Field(..., ge=0.0, le=1.0)  # Y start %
    w: float = Field(..., ge=0.0, le=1.0)  # Width %
    h: float = Field(..., ge=0.0, le=1.0)  # Height %


class PrinterUpdate(IgnoresNullForRequiredColumns):
    __orm_table__ = "printers"

    secret_actions: dict[str, Literal["keep", "clear", "replace"]] | None = None
    name: str | None = None
    ip_address: str | None = Field(
        default=None,
        max_length=253,
        pattern=r"^(\d{1,3}(\.\d{1,3}){3}|[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?)*)$",
    )
    access_code: str | None = None
    model: str | None = None
    location_id: int | None = None
    tag_ids: list[int] | None = None
    is_active: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _no_legacy_location(cls, values):
        return reject_legacy_key(values, "location", "location_id")

    cleanup_after_print: bool | None = None
    mqtt_connection_timeout: int | None = None
    print_hours_offset: float | None = None
    # A nullable column: an explicit null clears the rate (wear off for this printer).
    wear_cost_per_hour: float | None = Field(default=None, ge=0, le=100000)
    # Place in the AutoQueue printer order when it is "priority" (upstream #2915): lowest first.
    # A nullable column: an explicit null clears it (the printer goes last).
    dispatch_priority: int | None = Field(default=None, ge=0, le=100000)
    # Input shape validates the URL (N02); a nullable column, so an explicit null clears it.
    wled_config: WLEDConfig | None = None
    external_camera_url: str | None = None
    external_camera_type: str | None = None
    external_camera_enabled: bool | None = None
    external_camera_snapshot_url: str | None = None  # upstream #1177
    camera_rotation: int | None = None  # 0, 90, 180, 270 degrees
    camera_light_auto: Literal["inherit", "on", "off"] | None = None
    plate_detection_enabled: bool | None = None
    plate_detection_roi: PlateDetectionROI | None = None
    plate_detection_polygon: PlatePolygon | None = None
    stagger_interval_minutes: int | None = None
    # A nullable column: an explicit null goes back to the model's number.
    stagger_load: int | None = Field(default=None, ge=1, le=100_000)
    swap_mode_enabled: bool | None = None
    swap_profile: str | None = None
    require_plate_clear: bool | None = None
    # Plate changer (upstream #3575, G02 N14), counted in Swap mode only. A nullable column: an explicit null
    # capacity turns counting off. ``plates_remaining`` null with a capacity means "unchanged"; the count is
    # normally reset through ``POST /printers/{id}/refill-plates``.
    plate_capacity: int | None = Field(default=None, ge=1, le=999)
    plates_remaining: int | None = Field(default=None, ge=0, le=999)
    plate_changer_show_count: bool | None = None
    ams_policies: AmsPoliciesPatch | None = None

    @model_validator(mode="after")
    def _remaining_within_capacity(self):
        """Plates left can't exceed the capacity sent with them."""
        if (
            self.plate_capacity is not None
            and self.plates_remaining is not None
            and self.plates_remaining > self.plate_capacity
        ):
            raise ValueError("plates_remaining cannot exceed plate_capacity")
        return self


class PrinterResponse(PrinterBase):
    id: int
    # Immutable for the row's life, new for every row (m216): what a slicer connector remembers a printer by, since
    # the numeric id is reused on SQLite. Not the serial, never sensitive.
    connector_identity: str | None = None
    # The Bambu Studio model id of the mirrored printer config (``Printer.model_code``); None when unknown. A slicer
    # connector names its device by it, so it is never guessed.
    model_code: str | None = None
    is_active: bool
    # The place, resolved. ``location_id`` comes from PrinterBase and is what a
    # form posts back; this is what anything displaying it reads, so neither has
    # to look the other up.
    location: PrinterLocationOut | None = None
    # The labels, resolved — like ``location``, an object list for display and
    # ``tag_ids`` (inherited) for what a form posts back.
    tags: list[PrinterTagOut] = Field(default_factory=list)
    archived: bool = False
    # Not in PrinterBase: set in Edit Printer only, as upstream (#2915).
    dispatch_priority: int | None = None
    # Unbounded on the way out: one bad stored number must not break GET /printers.
    stagger_load: int | None = None
    # The stored shape (N02): one bad stored URL cannot break GET /printers, and a stored login is masked.
    wled_config: WLEDStoredConfig | None = None
    # The persisted intent, not the live handler — which is what the support
    # bundle's checkbox list wants: "what did the operator switch on".
    mqtt_recording: bool = False
    archived_at: datetime | None = None
    nozzle_count: int = 1  # 1 or 2, auto-detected from MQTT
    print_hours_offset: float = 0.0
    external_camera_url: str | None = Field(default=None, exclude=True)
    external_camera_type: str | None = None
    external_camera_enabled: bool = False
    external_camera_snapshot_url: str | None = Field(default=None, exclude=True)

    @computed_field
    @property
    def external_camera_url_configured(self) -> bool:
        return bool(self.external_camera_url)

    @computed_field
    @property
    def external_camera_snapshot_url_configured(self) -> bool:
        return bool(self.external_camera_snapshot_url)

    @computed_field
    @property
    def external_camera_host(self) -> str | None:
        from urllib.parse import urlsplit

        try:
            return urlsplit(self.external_camera_url or "").hostname
        except ValueError:
            return None

    camera_rotation: int = 0  # 0, 90, 180, 270 degrees
    camera_light_auto: Literal["inherit", "on", "off"] = "inherit"
    plate_detection_enabled: bool = False
    # Assembled from the four flat columns by ``Printer.plate_detection_roi`` — a
    # model property, because this response is validated straight off the ORM row.
    plate_detection_roi: PlateDetectionROI | None = None
    plate_detection_polygon: PlatePolygon | None = None
    stagger_interval_minutes: int = 0
    swap_mode_enabled: bool = False
    swap_profile: str | None = None
    plate_capacity: int | None = None
    plates_remaining: int | None = None
    plate_changer_show_count: bool = True

    @computed_field
    @property
    def plates_count_unknown(self) -> bool:
        """A plate count the changer could not book (G02 N14): the printer reads as empty until a person resets it,
        whatever ``plates_remaining`` still says -- the database may have refused that write too. Only on a printer
        that counts (Swap mode with a capacity), as ``plate_changer.reads_empty`` reads it."""
        from backend.app.services import plate_changer

        return plate_changer.counts(self) and plate_changer.is_count_unknown(self.id)

    # The whole namespaced object, defaults filled in — a row written before
    # m175, or one whose namespace was never set, still answers with the
    # policy that is in force rather than with an empty dict.
    #
    # ⚠️ Validated STRICTLY: a namespace whose shape does not parse (a
    # translucent colour, say) fails this response — and on ``GET /printers/``
    # that is the whole list, not one row. Acceptable because every writer goes
    # through the typed schema above, which refuses such a value on the wire;
    # the only way in is a hand-edited row. The SERVICE-side policy
    # (``services/ams_backup_compatibility``) is the lenient reader that keeps
    # the MQTT path working for exactly that case.
    ams_policies: AmsPolicies = Field(default_factory=AmsPolicies)
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class PrinterResponseWithSecret(PrinterResponse):
    """PrinterResponse + access_code. Returned ONLY to callers holding PRINTERS_UPDATE
    (Admin / Operator JWTs). Viewers and API keys get the bare PrinterResponse —
    access_code lets a caller talk to the printer's MQTT directly and bypass RBAC
    (upstream 9a432f00)."""

    access_code: str


class HMSErrorResponse(BaseModel):
    code: str
    attr: int = 0  # Attribute value for constructing wiki URL
    module: int
    severity: int  # 1=fatal, 2=serious, 3=common, 4=info
    actions: list[str] = []  # User-facing action keys from the HMS catalog (e.g. "RESUME_PRINTING")
    job_id: str | None = None  # subtask_id snapshot echoed back by HMS-aware commands
    # Canonical hex identifier the firmware uses to match HMS-related commands: 16 chars
    # for `hms[]`-array faults (full 64-bit attr+code), 8 chars for `print_error` faults.
    # The frontend echoes this back as HmsActionBody.print_error so we send the
    # firmware-recognised key, not the truncated short_code (#1830).
    full_code: str = ""


def hms_error_responses(errors) -> list[HMSErrorResponse]:
    """A printer's HMS faults (``PrinterState.hms_errors`` / ``hms_muted``) as API rows.

    Shared by the printer status route and the API-key status route, so a fault reads the same to the UI and to an
    API-key client (upstream #2919).
    """
    return [
        HMSErrorResponse(
            code=e.code,
            attr=e.attr,
            module=e.module,
            severity=e.severity,
            actions=e.actions,
            job_id=e.job_id,
            full_code=e.full_code,
        )
        for e in (errors or [])
    ]


class HmsMuteBody(BaseModel):
    """Hide / un-hide one ``hms[]`` entry on one printer (services/hms_mute).

    Only the 16-char stack key: an 8-char ``print_error`` fault is cleared by
    the printer through ``/hms/clear``, never hidden by us.
    """

    full_code: str = Field(min_length=16, max_length=16, pattern=r"^[0-9A-Fa-f]{16}$")


class PrinterPlacementRequest(BaseModel):
    """Place several printers at once: a location and / or tags, all or none.

    ``set_location`` says whether the place is part of the request at all --
    ``location_id: null`` alone could not tell "take them out of their place"
    from "leave the place alone".
    """

    printer_ids: list[int] = Field(..., min_length=1, max_length=500)
    set_location: bool = False
    location_id: int | None = None
    add_tag_ids: list[int] = Field(default_factory=list, max_length=200)
    remove_tag_ids: list[int] = Field(default_factory=list, max_length=200)


class HmsActionBody(BaseModel):
    # Canonical hex identifier (HMSErrorResponse.full_code): 8 chars for `print_error`
    # faults, 16 chars for `hms[]`-array faults. Length-bounded to those two valid shapes.
    print_error: str = Field(..., min_length=8, max_length=16, pattern=r"^[0-9A-Fa-f]{8}([0-9A-Fa-f]{8})?$")
    # One of the HMSAction enum values. Length-capped to keep stray input from the dispatcher.
    action: str = Field(..., min_length=1, max_length=64)
    # The subtask_id snapshot from the HMSError that surfaced this dialog. Optional.
    job_id: str | None = Field(default=None, max_length=64)


class AmsTrayActual(BaseModel):
    """The spool BEHIND an advertised profile (backup-compatibility emulation).

    ⚠️ ``PrinterStatus`` is a strict response model, so a field that is not
    declared here is silently DROPPED from the REST payload — which is what
    happened until 0.5.7: the WebSocket shaper
    (``printer_manager.printer_state_to_dict``) carried ``actual`` and the REST
    one (``routes/printers._build_printer_status``) did not, so every refetch
    replaced the merged tray object with a masked one and the frontend fell
    back to the advertised profile. Both shapers fill this; keep them in step.
    """

    tray_color: str | None = None
    tray_type: str | None = None
    tray_info_idx: str | None = None
    cols: list[str] = []


class AMSTray(BaseModel):
    id: int
    # ``None`` whenever nothing is masked on this slot — the live fields below
    # stay exactly as the printer reports them either way.
    actual: AmsTrayActual | None = None
    tray_color: str | None = None
    tray_type: str | None = None
    tray_sub_brands: str | None = None  # Full name like "PLA Basic", "PETG HF"
    tray_id_name: str | None = None  # Bambu filament ID like "A00-Y2" (can decode to color)
    tray_info_idx: str | None = None  # Filament preset ID like "GFA00"
    remain: int = 0
    # Grams left, as the firmware itself computes them. ⚠️ -1 means "not
    # provided", which is what BS's own default is and what most hardware
    # returns: no AMS weighs anything, and the figure is derived from RFID plus
    # spool rotation, so it exists only for tagged spools. Present here so a
    # reading is used when there is one — BS prefers it over the percentage for
    # the same reason we do (see ``DevAmsTray::get_filament_remain_weight``).
    remain_g: int = -1
    # Every colour this spool carries. A single-colour spool gets a one-item
    # list, so callers never have to ask which shape they got — BS applies the
    # same fallback (``cols = [tray_color]`` when the field is absent).
    cols: list[str] = []
    # BS ``DevFilaColorType``. ⚠️ The numbering is not what the names suggest:
    # **0 = MULTI, 1 = GRADIANT, 2 = SINGLE** — so a ``ctype`` of 0 means
    # multi-colour, not "none". Absent → derived from the list length, as BS
    # does: more than one colour is MULTI, otherwise SINGLE.
    #
    # ⚠️ And the rendering rule is the reverse of the names again (AMSItem.cpp):
    # CTYPE_MULTI draws a smooth GRADIENT between the first and last colour,
    # while everything else with more than one colour draws equal stripes.
    # Copied as found; it is the reference behaviour, not a mistake to correct.
    ctype: int | None = None
    k: float | None = None  # Pressure advance value (from tray or K-profile lookup)
    cali_idx: int | None = None  # Calibration index for K-profile lookup
    tag_uid: str | None = None  # RFID tag UID (any tag)
    tray_uuid: str | None = None  # Bambu Lab spool UUID (32-char hex)
    nozzle_temp_min: int | None = None  # Min nozzle temperature
    nozzle_temp_max: int | None = None  # Max nozzle temperature
    drying_temp: int | None = None  # RFID-recommended drying temp
    drying_time: int | None = None  # RFID-recommended drying time (hours)
    state: int | None = None  # AMS tray state: 9=empty, 10=spool present not loaded, 11=loaded
    # Firmware's authoritative "spool physically present" bit (from tray_exist_bits).
    # True for a non-RFID spool the firmware can't identify — the UI shows "?" rather
    # than "Empty" (upstream #2527). None when the bitmask was unavailable (→ the
    # state-based fallback).
    exists: bool | None = None

    @computed_field
    @property
    def routing_type(self) -> str | None:
        """Type for tentative slot picks in the dialog, derived from the real spool."""
        if self.actual is not None:
            return routing_filament_type(self.actual.tray_type, self.actual.tray_info_idx) or None
        return routing_filament_type(self.tray_type, self.tray_info_idx) or None


class AMSDryingZone(BaseModel):
    """One drying zone of a rack AMS (AMS 3H / 3P), Studio's ``DevAmsZone`` — shown, not acted on."""

    zone_id: int = 0
    slots: list[int] = []  # the unit's slots (0-based) in this zone
    temp: float | None = None
    humidity: int | None = None  # percent
    dry_status: int = 0  # ``info`` bits 4-7, as a unit's
    dry_time: int = 0  # minutes remaining
    can_dry: bool = False  # exactly two slots (``DevAmsZone::SupportDrying``)


class AMSUnit(BaseModel):
    id: int
    humidity: int | None = None
    temp: float | None = None
    is_ams_ht: bool = False  # True for AMS-HT (single spool), False for regular AMS (4 spools)
    tray: list[AMSTray] = []
    serial_number: str = ""  # AMS unit serial number (sn from MQTT)
    sw_ver: str = ""  # AMS firmware version (from get_version info.module)
    dry_time: int = 0  # Minutes remaining (0 = not drying, >0 = drying active)
    dry_countdown_stalled: bool = False  # The timer is held but not running (a parked command)
    dry_status: int = 0  # 0=Off, 1=Checking, 2=Drying, 3=Cooling, 4=Stopping, 5=Error
    dry_sub_status: int = 0  # 0=Off, 1=Heating, 2=Dehumidify
    dry_sf_reason: list[int] = []  # Cannot-dry reasons from firmware (see CannotDryReason)
    dry_target_temp: int | None = None  # Active-cycle target °C (Bambu doesn't echo this)
    dry_filament: str | None = None  # Active-cycle filament name we sent
    dry_duration_hours: int | None = None  # Active-cycle length we sent; None when unknown (upstream #3892)
    module_type: str = ""  # "ams", "n3f", "n3s"
    # Studio's ``DevAmsType`` (``info`` bits 0-3; utils/tray_ids.AmsType): 1 AMS,
    # 2 Lite, 3 AMS 2 Pro, 4 AMS-HT, 5 A2L Lite, 6 AMS 3H, 7 AMS 3P.
    ams_type: int | None = None
    slot_count: int = 0  # slots the unit reported (a rack AMS has one per PrintTool)
    is_rack_ams: bool = False  # AMS 3H / AMS 3P
    drying_zones: list[AMSDryingZone] = []  # rack AMS only
    # A rack AMS with its dryer: an AMS 3H's two-slot zone, an AMS 3P's P3C "ht" module.
    rack_dryer: bool = False
    # A rack AMS's dryer (upstream #3892): the slots it heats (``direct_rack.dry_zone_slots``,
    # empty until reported), its humidity (%) and its zone's temperature.
    # None for a unit that dries as a whole or cannot dry.
    dryer_slots: list[int] | None = None
    dryer_humidity: int | None = None
    dryer_temp: float | None = None


class DryingPlanTray(BaseModel):
    """One tray of an AMS dryer in its drying plan (upstream #3892); see services/drying_plan.TrayDrying."""

    slot: int  # 0-based slot in the unit (a rack AMS's 0-8)
    material: str | None = None  # tray_type's first word, upper case; None for an empty slot
    filament_id: str | None = None  # tray_info_idx
    name: str | None = None  # Studio's preset name for filament_id, else the tray's own name
    filament: str | None = None  # the material the start command would name
    source: Literal["studio", "tag", "material"] | None = None  # None: no settings, adds nothing
    temp: int | None = None  # °C this spool takes in this dryer (capped while printing)
    hours: int | None = None
    fully_dryable: bool | None = None  # Studio: this AMS type dries it completely; None when unknown
    heat_distortion_temp: int | None = None  # Studio's, for this AMS type; None when unknown
    opted_out: bool = False  # the material table's empty row for this material: never dried automatically
    limiting: bool = False  # set the plan's temperature
    longest: bool = False  # set the plan's time
    # The printer reports the slot empty; the inventory spool assigned to it
    # (put in without feeding the filament) was planned instead.
    assigned_not_loaded: bool = False
    # A rack AMS slot the printer reports empty whose filament is fed to the
    # same hotend through its bypass inlet: planned from that external input.
    bypass: bool = False


class DryingPlanResponse(BaseModel):
    """What an AMS dryer should dry at, as auto-drying would (upstream #3892)."""

    printer_id: int
    ams_id: int
    dryer: str  # the dryer: "n3f" AMS 2 Pro, "n3s" AMS HT, "n10a" AMS 3H, "n11a" AMS 3P
    printing: bool  # whether the values are the ones for drying while printing
    # The slots the dryer heats; None when it heats the whole unit, empty when
    # a rack AMS has not reported its dryer's slots yet.
    dryer_slots: list[int] | None = None
    temp: int | None = None  # None when no tray in the dryer has settings
    hours: int | None = None
    filament: str | None = None
    # Studio's recommendation needs these slots' filament ends out of the inlet
    # (heat distortion temp below temp); inlet_safe_temp needs none. Auto-drying uses it.
    inlet_safe_temp: int | None = None
    pull_out_slots: list[int] = []
    limiting_slots: list[int] = []
    longest_slots: list[int] = []
    trays: list[DryingPlanTray] = []


class NozzleInfoResponse(BaseModel):
    nozzle_type: str = ""  # canonical material: "stainless_steel" / "hardened_steel" / ...
    nozzle_flow: str = ""  # parsed flow: "standard" / "high_flow" / "tpu_high_flow"
    nozzle_diameter: str = ""  # e.g., "0.4"


class NozzleRackSlot(BaseModel):
    """A nozzle rack hotend: the H2C's six docks, or a direct-connected rack's (H3C, P3C) PrintTools.

    ``id`` below 0x10 is a hotend on a toolhead, 0x10 and up one in the rack
    (Studio ``DevNozzleSystem``); ``addr_id`` is a direct rack's fixed dock
    0..N-1, shown as PrintTool ``addr_id + 1``.
    """

    id: int = 0
    nozzle_type: str = ""
    nozzle_diameter: str = ""
    wear: int | None = None
    stat: int | None = None  # Nozzle status (e.g. mounted/docked)
    max_temp: int = 0  # Max temperature rating °C (0 = not set)
    serial_number: str = ""  # Nozzle serial number
    filament_color: str = ""  # RGBA hex ("00000000" = no filament)
    filament_id: str = ""  # Bambu filament ID
    filament_type: str = ""  # Material type (e.g. "PLA", "PETG")
    # The nozzle's own counters, as BambuStudio reads them (None = not reported):
    print_time_s: int | None = None  # seconds this nozzle has printed ("p_t")
    switch_count: int | None = None  # times it was switched into use ("c_t")
    # A direct-connected rack (None elsewhere):
    addr_id: int | None = None  # the dock 0..N-1
    print_tool: int | None = None  # addr_id + 1, as a person reads it
    current_temp: float | None = None  # this hotend's own temperature
    target_temp: float | None = None
    temp_status: int | None = None  # 0 idle, 1 heating, 2 keeping, 3 cooling (``stat`` bits 3-4)
    bind_ams: list[int] | None = None  # sub-AMS units bound to this hotend


class AirductFan(BaseModel):
    """One fan reported through ``device.airduct.parts`` (#2576).

    Presence in the list means the fan physically exists — the printer reports
    only fitted parts, so there is no model table to keep in step with the
    hardware. That matters on the P2S, where both the second auxiliary fan and
    the exhaust fan are add-on kits.
    """

    part_id: int  # BS AIR_FUN index. 2 / 10 = the two aux fans, 3 = chamber/exhaust
    speed: int  # 0-100 %
    range_start: int = 0
    range_end: int = 100
    # What the active airduct mode does with this fan — BS's own three outcomes
    # (``FanControlNew::update_mode``):
    #   "ctrl" — the user may set a speed
    #   "off"  — the mode forces it off; BS writes "Off" where the slider was
    #   "auto" — the firmware drives it; BS writes "Auto"
    # ⚠️ "auto" is the one a boolean could not express, and it is not cosmetic:
    # it used to read as controllable, so we offered a slider, sent the command
    # and the mode overrode it.
    control: str = "ctrl"
    # Kept so an older frontend does not lose the control it already has; it
    # answers the narrower question the write path asks (``control == "ctrl"``).
    controllable: bool = True
    label_key: str | None = None  # i18n key under ``printers.fans.*`` when recognised
    label: str | None = None  # BambuStudio's own name, verbatim, as the fallback


class ExtruderSlotResponse(BaseModel):
    """Which AMS slot one hotend is fed from (``device.extruder.info[i].snow``).

    ``tray_now`` is one value for the whole printer; on a dual-nozzle machine
    with both hotends loaded it names only one of them (upstream 9500c046).
    """

    # None when the hotend is fed from no slot.
    ams_id: int | None = None
    slot_id: int | None = None
    has_filament: bool = False


class FilaSwitchResponse(BaseModel):
    """Filament Track Switch (FTS) state — accessory that mediates AMS-to-extruder routing.

    When installed, the AMS info field reports bits 8-11 = 0xE (uninitialized)
    because slots are dynamically routed via the FTS rather than tied to a
    specific extruder. Frontend uses ``installed`` to suppress the per-extruder
    slot filter in the print modal. Upstream Bambuddy #1162.
    """

    installed: bool = False
    # in[track] = currently loaded slot for that track (-1 = empty)
    in_slots: list[int] = []
    # out[track] = extruder this track terminates at (0 = right, 1 = left)
    out_extruders: list[int] = []
    stat: int = 0
    info: int = 0
    # BambuStudio DevFilaSwitch::IsReady — every AMS bound to one of the two
    # inlets. Until then a load cannot be routed (upstream 9500c046).
    ready: bool = False


class AmsLabelBody(BaseModel):
    label: str = Field(..., min_length=1, max_length=100)
    ams_serial: str = Field(default="", max_length=50)


# The stored indexes of a printer's external inputs, (255, 0..8): 0 / 1 everywhere (254 / 255),
# 2..8 a direct rack's further inputs (utils/tray_ids.external_slot_index).
EXTERNAL_INPUT_INDEXES = range(0, 9)

# Characters refused in a link's host name: the URL Standard's forbidden host code points,
# and "%" (a browser decodes it, so the host opened would not be the one stored).
_FORBIDDEN_HOST_CHARS = frozenset(" #%/:<>?@[\\]^|")
# A host a browser reads as an IPv4 address: its last label is a number, decimal or 0x hex
# (the URL Standard's "ends in a number" rule).
_ENDS_IN_A_NUMBER = re.compile(r"(?:\d+|0[xX][0-9a-fA-F]*)", re.ASCII)
_IPV4_PART = re.compile(r"(?:0|[1-9]\d{0,2})", re.ASCII)
_PORT = re.compile(r"\d{0,5}", re.ASCII)


def _validate_external_input_link(value: str | None) -> str | None:
    """An external input's link: empty means none, anything else an absolute http(s) URL (upstream #3874).

    Only http and https: the link is opened from the slot's menu, and another scheme
    (javascript:, data:, file:) would run or read something there. Written as a browser must
    read it, so the page opened is the one stored: ``scheme://``, no whitespace, control,
    invisible or backslash characters, a host without characters a browser rewrites, an IPv4
    address only as four decimal parts, an IPv6 address without a zone, a port from 1 to 65535.
    LAN addresses and plain http are accepted on purpose. The frontend applies the same rules
    (``utils/externalInput.ts``) and says why in the person's language; these messages are the
    backstop.
    """
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if any(
        ch.isspace() or ch == "\\" or ord(ch) < 32 or 127 <= ord(ch) < 160 or unicodedata.category(ch) == "Cf"
        for ch in stripped
    ):
        raise ValueError("Link must not contain spaces, backslashes, control or invisible characters")
    scheme, sep, rest = stripped.partition("://")
    if not sep or scheme.lower() not in ("http", "https"):
        raise ValueError("Link must start with http:// or https://")
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    host_port = authority.rpartition("@")[2]
    if host_port.startswith("["):
        literal, bracket, after = host_port[1:].partition("]")
        if not bracket or "%" in literal:
            raise ValueError("Link must name a valid host")
        try:
            ipaddress.IPv6Address(literal)
        except ValueError as exc:
            raise ValueError("Link must name a valid host") from exc
        if after and not after.startswith(":"):
            raise ValueError("Link must name a valid host")
        port = after.removeprefix(":") if after else None
    else:
        host, colon, port_text = host_port.partition(":")
        port = port_text if colon else None
        if not host or any(c in _FORBIDDEN_HOST_CHARS for c in host):
            raise ValueError("Link must name a valid host")
        labels = host.split(".")
        last = labels[-1] if labels[-1] or len(labels) == 1 else labels[-2]
        if _ENDS_IN_A_NUMBER.fullmatch(last) and (
            len(labels) != 4 or not all(_IPV4_PART.fullmatch(part) and int(part) <= 255 for part in labels)
        ):
            raise ValueError("Link must name a valid IPv4 address (four numbers from 0 to 255)")
    if port and (not _PORT.fullmatch(port) or not 1 <= int(port) <= 65535):
        raise ValueError("Link must have a port from 1 to 65535")
    try:
        urlparse(stripped).port  # noqa: B018 -- the same URL as Python reads it
    except ValueError as exc:
        raise ValueError("Link is not a valid URL") from exc
    return stripped


class ExternalInputBody(IgnoresNullForRequiredColumns):
    """``PUT /printers/{id}/external-inputs/{ext_index}``: one external input's name and link.

    Both empty (or null) clear the input back to its default label. Both columns are nullable,
    so a null here is a clear, never a write into a NOT NULL column.
    """

    __orm_table__ = "external_input_settings"

    name: str | None = Field(default=None, max_length=50)
    link: str | None = Field(default=None, max_length=500)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str | None:
        stripped = value.strip() if value else ""
        return stripped or None

    @field_validator("link")
    @classmethod
    def _check_link(cls, value: str | None) -> str | None:
        return _validate_external_input_link(value)


class ExternalInputSetting(BaseModel):
    """One external input's name and link; either may be None."""

    name: str | None = None
    link: str | None = None


class PrintOptionsResponse(BaseModel):
    """AI detection and print options from xcam data."""

    # Core AI detectors
    spaghetti_detector: bool = False
    print_halt: bool = False
    halt_print_sensitivity: str = "medium"  # Spaghetti sensitivity
    first_layer_inspector: bool = False
    printing_monitor: bool = False
    buildplate_marker_detector: bool = False
    allow_skip_parts: bool = False
    # Additional AI detectors (decoded from cfg bitmask)
    nozzle_clumping_detector: bool = True
    nozzle_clumping_sensitivity: str = "medium"
    pileup_detector: bool = True
    pileup_sensitivity: str = "medium"
    airprint_detector: bool = True
    airprint_sensitivity: str = "medium"
    auto_recovery_step_loss: bool = True
    filament_tangle_detect: bool = False


class ModelCompatibilityResponse(BaseModel):
    models: dict[str, list[str]]


class NextPauseResponse(BaseModel):
    """The next pause the slicer put into the running print (``services/pause_forecast``).

    ``minutes`` is an estimate given only at Standard speed for a file that carries
    time markers; otherwise only the layer is known.
    """

    layer: int
    minutes: int | None = None


class PandaBreathState(BaseModel):
    """What a Panda Breath reports, as the printer card shows it (upstream #1466)."""

    device_id: str
    online: bool | None = None
    chamber_temp: float | None = None
    target_temp: float | None = None
    work_on: bool | None = None
    mode: str | None = None
    filament_drying_mode: str | None = None
    drying_running: bool | None = None
    drying_remaining_min: float | None = None


class PandaBreathCommand(BaseModel):
    """One change for a printer's Panda Breath: exactly one field set."""

    work_on: bool | None = None
    mode: Literal["auto mode", "power on", "filament drying"] | None = None
    target_temp: int | None = Field(default=None, ge=0, le=60)


class QueuePreheat(BaseModel):
    """A queue job heating the printer before its start (upstream #3839). No job name: the status names a
    job only by its bound run's archive, and the run is bound after this stage; the queue row names it."""

    queue_item_id: int | None = None
    # The job's owner, for whether Start now is offered; the route asks the row itself.
    created_by_id: int | None = None
    # "preheat": heating to the targets; "soak": holding them.
    stage: Literal["preheat", "soak"]
    bed_target: int
    # 0 when the job wants no chamber temperature.
    chamber_target: int = 0
    # The printer has a chamber sensor, so the chamber target is waited for.
    chamber_measured: bool = False
    started_at: str
    # When the wait for the targets gives up (the max wait setting).
    wait_ends_at: str | None = None
    soak_seconds: int = 0
    soak_ends_at: str | None = None
    # The wait ended at the limit before the targets were reached.
    timed_out: bool = False
    bed_reached: float | None = None
    chamber_reached: float | None = None


class PrinterStatus(BaseModel):
    id: int
    name: str
    # Which printer this status describes, by the identity a slicer connector holds it by: SQLite gives a deleted
    # printer's id to the next one, and a status read by id must not be taken for the printer that had it before.
    connector_identity: str | None = None
    connected: bool
    effective_model: str | None = None
    state: str | None = None
    current_print: str | None = None
    subtask_name: str | None = None
    gcode_file: str | None = None
    progress: float | None = None
    remaining_time: int | None = None
    layer_num: int | None = None
    total_layers: int | None = None
    total_layers_source: Literal["mqtt", "file", "unknown"] = "unknown"
    # Absent (None) whenever it is not known: no file, no proven run, not RUNNING, no pause ahead.
    next_pause: NextPauseResponse | None = None
    temperatures: dict | None = None
    cover_url: str | None = None
    hms_errors: list[HMSErrorResponse] = []
    # Stack entries the operator hid on this printer (services/hms_mute) —
    # excluded from ``hms_errors`` so badges, notifications and the relay all
    # go quiet together; carried here so the modal can list and un-hide them.
    hms_muted: list[HMSErrorResponse] = []
    ams: list[AMSUnit] = []
    ams_exists: bool = False
    vt_tray: list[AMSTray] = []  # Virtual tray / external spool(s)
    # True only when the card is usable (BS ``HAS_SDCARD_NORMAL``). ABNORMAL and
    # READONLY are cards the printer is complaining about — they used to read as
    # healthy here because the parser matched a substring of the state name.
    sdcard: bool = False
    # The full BS state: 0 none · 1 normal · 2 abnormal · 3 read-only. Exposed so
    # the UI can say WHICH problem instead of collapsing three answers into
    # "not inserted".
    sdcard_state: int = 0
    store_to_sdcard: bool = False  # Store sent files on SD card
    timelapse: bool = False  # Timelapse recording active
    ipcam: bool = False  # Live view enabled
    wifi_signal: int | None = None  # WiFi signal strength in dBm
    wired_network: bool = False  # Ethernet connection detected
    door_open: bool = False  # Enclosure door open (X1/X1C/X1E via home_flag, X2D via stat; bit 23)
    nozzles: list[NozzleInfoResponse] = []  # Nozzle hardware info (index 0=left/primary, 1=right)
    nozzle_rack: list[NozzleRackSlot] = []  # H2C 6-nozzle tool-changer rack
    print_options: PrintOptionsResponse | None = None  # AI detection and print options
    # Calibration stage tracking
    stg_cur: int = -1  # Current stage number (-1 = not calibrating)
    stg_cur_name: str | None = None  # Human-readable current stage name
    stg: list[int] = []  # List of stage numbers in calibration sequence
    stg_names: list[
        str
    ] = []  # Human-readable name per entry in ``stg`` (parallel list) — drives the calibration progress flow
    # Firmware states that stop the printer accepting work. Both come from the
    # printer's own push, not from any cloud account.
    #   consistency_request — module versions disagree; BambuStudio's wording is
    #     "The firmware version is abnormal. Repairing and updating are required
    #     before printing." Reachable after an SD-card update.
    #   force_upgrade — an update the printer insists on before it will continue.
    firmware_consistency_request: bool = False
    firmware_force_upgrade: bool = False
    # Air conditioning mode (0=cooling, 1=heating, 2=exhaust, 3=full cooling)
    airduct_mode: int = 0
    # The mode ids this printer actually offers, from its own ``modeList``.
    # ⚠️ Never a fixed list of four: BS builds one button per reported mode
    # (``FanControlPopupNew::CreateDuct``), so a machine that lists two gets two.
    # Empty means the printer reports no air duct — the old protocol, where the
    # mode is not a thing that can be chosen.
    airduct_modes: list[int] = []
    # ``device.airduct.subMode`` — the "Filter" toggle: 1 on, 0 off, -1 absent.
    airduct_sub_mode: int = -1
    # Whether that toggle exists at all (BS ``fun`` bit 46). It belongs to the
    # cooling mode alone, so the frontend needs both this and the current mode.
    supports_cooling_filter: bool = False
    # Print speed level (1=silent, 2=standard, 3=sport, 4=ludicrous)
    speed_level: int = 2
    # Chamber light on/off
    chamber_light: bool = False
    # Whether the printer has a light we can switch (a chamber_light node in
    # its lights_report); off until the first report of a connection.
    has_chamber_light: bool = False
    # Active extruder for dual nozzle (0=right, 1=left)
    active_extruder: int = 0
    # AMS mapping for dual nozzle: which AMS is connected to which nozzle
    ams_mapping: list[int] = []
    # Per-AMS extruder map: {ams_id: extruder_id} where 0=right, 1=left
    ams_extruder_map: dict[str, int] = {}
    # Filament Track Switch (FTS) accessory — when installed, AMS reports bits
    # 8-11 = 0xE (uninitialized) and routing is dynamic via the FTS. Null when
    # not installed so the frontend keeps applying the per-extruder filter on
    # regular dual-nozzle printers. Upstream #1162.
    fila_switch: FilaSwitchResponse | None = None
    fila_switch_pending_confirmation: bool = False
    # Which switch inlet each AMS feeds, {ams_id: "A" | "B"} (upstream 7a42e0a7).
    # Empty unless a switch is installed.
    ams_switch_inlet: dict[str, str] = {}
    # Which AMS slot each hotend is fed from, keyed by extruder id as a string
    # ("0" = right/main, "1" = left/deputy). Empty on printers that do not
    # report ``device.extruder.info`` (upstream 9500c046).
    extruder_slots: dict[str, ExtruderSlotResponse] = {}
    # BS ``ams_preload_version`` (``fun2`` bits 21-22), None until reported.
    ams_preload_version: int | None = None
    # Currently loaded tray (global ID, utils/tray_ids): an external input's own
    # id (254/255; 247-255 on a direct rack), 255 = no filament
    tray_now: int = 255
    # A direct-connected nozzle rack (H3C, P3C): one toolhead with ``rack_size``
    # PrintTools, one external input each (utils/tray_ids.TrayLayout).
    direct_rack: bool = False
    rack_size: int = 0
    # A direct rack: ``tray_now`` 255 is PrintTool 1's input, not "nothing" — the
    # toolhead's ``snow`` said so (utils/tray_ids.TrayLayout.main_input_loaded).
    direct_rack_input_loaded: bool = False
    # A direct rack: each tray's load / unload / RFID verdict
    # (``services/direct_rack_actions`` — Bambu Studio's per-tray rule, the routes
    # refuse by it) and the running filament change with its hand-step prompt.
    rack_slot_actions: list[dict] = []
    # ``{"trays": [...], "refusal": code | None}``: what an Unload all takes now (one command).
    rack_unload_all: dict | None = None
    filament_change: dict | None = None
    # Runout / filament-replacement guidance (upstream #2587). Populated only while
    # the print is PAUSED. Both are global tray IDs (utils/tray_ids) so the
    # frontend can highlight them with the same logic it uses for tray_now:
    #   expected_tray = the slot the firmware now expects filament in (from tray_tar).
    #                   None when idle, not paused, or the slot can't be resolved
    #                   (multi-AMS ambiguity) — the UI then says "check the printer".
    #   previous_tray = the slot loaded before the pause, i.e. the one that ran out
    #                   (from tray_pre). None when unknown.
    expected_tray: int | None = None
    previous_tray: int | None = None
    # AMS status for filament change tracking
    # Main status: 0=idle, 1=filament_change, 2=rfid_identifying, 3=assist, 4=calibration
    ams_status_main: int = 0
    # Sub status: specific step within filament change (when main=1)
    # Known values: 4=retraction, 6=load verification, 7=purge
    ams_status_sub: int = 0
    # mc_print_sub_stage - filament change step indicator used by OrcaSlicer/BambuStudio
    mc_print_sub_stage: int = 0
    # Timestamp of last AMS data update (for RFID refresh detection)
    last_ams_update: float = 0.0
    # Number of printable objects in current print (for skip objects feature)
    printable_objects_count: int = 0
    # Whether the source 3MF supports per-object skipping (gcode_label_objects
    # AND exclude_object both true in slicer profile). UI gates the skip
    # button on this AND printable_objects_count >= 2.
    skip_objects_supported: bool = False
    # MQTT recording (0.5.3). The size rides along because nothing caps the
    # file: the number on the card is what makes a recording nobody remembers
    # starting visible, rather than something found when the disk fills.
    mqtt_recording: bool = False
    mqtt_recording_bytes: int = 0
    # Fan speeds (0-100 percentage, None if not available for this model)
    cooling_fan_speed: int | None = None  # Part cooling fan
    big_fan1_speed: int | None = None  # Auxiliary fan
    big_fan2_speed: int | None = None  # Chamber/exhaust fan
    heatbreak_fan_speed: int | None = None  # Hotend heatbreak fan
    # Fans reported only through ``device.airduct`` (#2576). The second
    # auxiliary fan — an add-on kit on the P2S, factory-fitted on the X2D — has
    # no flat ``big_fanX_speed`` field at all, which is why nothing could show
    # it. The list carries only fans that physically exist, so its contents are
    # the hardware check; there is no per-model table.
    #
    # ``label_key`` is an i18n key under ``printers.fans.*`` when we recognise
    # BambuStudio's own name for it, ``label`` is that name verbatim. Both come
    # from the mirrored per-model config and depend on the airduct mode — the
    # same part id is a different fan on the P2S and the X2D.
    airduct_fans: list[AirductFan] = Field(default_factory=list)
    # What each heater will accept, as ``{"nozzle": [min, max], "bed": …,
    # "chamber": …}``. Published so the UI bounds its inputs off the same rule
    # the backend clamps with — a second copy in the browser is a copy that
    # disagrees the first time a printer reports a range of its own.
    temperature_limits: dict[str, list[int]] = Field(default_factory=dict)
    # Per-extruder "a hotend is fitted", keyed by extruder id. ⚠️ A MISSING key
    # means the machine cannot detect this at all (the A and P series), which is
    # not the same as False — only an explicit False may refuse a heat request.
    ext_has_nozzle: dict[int, bool] = Field(default_factory=dict)
    # Whether the chamber can be COMMANDED, not merely read. The X1C and P2S
    # report a chamber temperature they have no way of changing, so without
    # this the UI would offer a control the backend answers 409 to.
    supports_chamber_heater: bool = False
    # Which axes the printer reports as homed, keyed "x"/"y"/"z".
    # ⚠️ This is the printer's own answer, replacing a per-browser-session
    # guess that was wrong in both directions: homing from the machine's own
    # screen still prompted, and losing home after our command did not.
    axis_at_home: dict[str, bool] = Field(default_factory=dict)
    # Whether Z carries the toolhead (i3 bed-slinger: A1 / A1 Mini / A2L)
    # rather than the bed. ⚠️ For WORDING only — "Z" / "toolhead" instead of
    # "Bed" / "plate", as BambuStudio labels it. The sign flip stays in
    # ``BambuMQTTClient.move_axis``; the UI must never flip it.
    is_bed_slinger: bool = False
    # Per-extruder "filament is loaded", keyed by extruder id. Parsed since the
    # AMS-firmware guard needed it; published so the extruder graphic can show
    # what is actually in the machine instead of a picture that always agrees.
    ext_has_filament: dict[int, bool] = Field(default_factory=dict)
    # Whether a timelapse can be recorded, where it would go, and whether that
    # place is nearly full. ⚠️ ``can_enable`` is the printer's answer, not the
    # model's: a missing, unreadable or read-only card each refuse it, and
    # internal storage or a timelapse kit each excuse the card entirely.
    timelapse_capability: dict = Field(default_factory=dict)
    # Which media this printer has, which one the file browser opens, and where
    # a print may go. ⚠️ Must be passed explicitly by the endpoint below — this
    # response is hand-built rather than serialised from
    # ``printer_state_to_dict``, so a field added only there never arrives.
    storage_capability: dict = Field(default_factory=dict)
    # Firmware version (from info.module[name="ota"].sw_ver)
    firmware_version: str | None = None
    # Developer LAN mode: True = enabled, False = disabled (MQTT encryption), None = unknown
    developer_mode: bool | None = None
    # AMS Filament Backup (auto_switch_filament): True = on, False = off, None = unknown (#1766)
    ams_auto_switch_filament: bool | None = None
    # Firmware-reported ``filam_bak`` groups: extruder id -> lists of global tray ids.
    # None means this printer/firmware has not reported the field.
    ams_backup_groups: dict[int, list[list[int]]] | None = None
    # Currently executing macro name (None = no macro running)
    macro_executing: str | None = None
    # Queue plate-clear gate (#961): True means the printer is waiting on
    # user confirmation before the next auto-dispatch. False means the gate
    # is released (either never armed, or user/swap cleared it).
    awaiting_plate_clear: bool = False
    # A queue job's preheat / heat soak in progress (upstream #3839).
    queue_preheat: QueuePreheat | None = None
    # Whether "Repeat" has a finished queue row to re-arm. The gate can be
    # armed with nothing behind it (a print on a queue-less printer, one that
    # was already running when BamDude came up, or a completion handler still
    # busy fetching the 3MF); the card draws Repeat only when this is True.
    repeat_available: bool = False
    # AMS drying support
    supports_drying: bool = False
    # AMS "Print While Drying" — drying mid-print. Verified per Bambu wiki release notes;
    # see _DRY_WHILE_PRINTING_MIN_FIRMWARE in printer_manager.py for the matrix.
    supports_drying_while_printing: bool = False
    # The AMS can dry, but only from the printer's own screen (P1 series, #2533).
    # supports_drying is False on these; the UI keeps the control visible but
    # disabled and says why, rather than dropping it without explanation.
    drying_screen_only: bool = False
    # Linked archive for the active print (resolved via subtask_id). Frontend
    # uses this to fetch plate metadata and show the plate name when the source
    # 3MF is multi-plate (upstream #881 follow-up).
    current_archive_id: int | None = None
    # Whether that run is an archive entry (``archive_listing``): False for a calibration
    # print — the card then asks no plates, offers no copy, links no archive. None with no id.
    current_run_listed: bool | None = None
    # 1-indexed plate number parsed from gcode_file (e.g. /Metadata/plate_2.gcode).
    # Set for every active print regardless of plate count; the frontend decides
    # whether to render it based on current_archive_id's is_multi_plate flag.
    current_plate_id: int | None = None
    # The BIQU Panda Breath bound to this printer (upstream #1466), None without one.
    panda_breath: PandaBreathState | None = None


class DiagnosticCheck(BaseModel):
    """One connection-diagnostic check result.

    ``id`` is a stable key (port_mqtt, port_ftps, port_rtsps,
    macos_local_network, network_mode, subnet, mqtt_auth, developer_mode, …);
    the frontend renders the localized title and fix text from id + status.
    ``params`` carries interpolation values (e.g. network mode, IP addresses)
    for that text.

    Not every check is emitted on every run: ``macos_local_network`` appears
    only on macOS, the only platform it can say anything about.
    """

    id: str
    status: str  # "pass" | "fail" | "warn" | "skip"
    params: dict = Field(default_factory=dict)


class PrinterDiagnosticResult(BaseModel):
    """Result of a printer connection diagnostic run."""

    printer_id: int | None = None
    ip_address: str
    overall: str  # "ok" | "warnings" | "problems"
    checks: list[DiagnosticCheck]


class DiagnosticRequest(BaseModel):
    """Pre-save (Add Printer) connection diagnostic request.

    serial_number + access_code are optional: when both are present the
    diagnostic also probes MQTT credentials, otherwise only the
    network-level checks run. ``model`` is the one the form names: it picks
    the camera port to probe (both, without one) and the file service's TLS cap.
    """

    ip_address: str
    serial_number: str | None = None
    access_code: str | None = None
    model: str | None = None


class MQTTRecordingRequest(BaseModel):
    """Start or stop recording this printer's MQTT traffic to a file.

    One flag, deliberately: there is no duration and no size limit to pass.
    Recording runs until it is switched off, because a limit that trips just
    before the fault reproduces is worse than a large file — the printer card
    carries the file size instead, so a forgotten recording is visible.
    """

    enabled: bool


class DefectsWriteIn(BaseModel):
    """What came out bad on the print that is waiting on the plate: per part when
    it has part rows, else one flat count. Absolute, clamped server-side."""

    parts: list[ArchivePartDefective] | None = None
    defective_count: int | None = Field(default=None, ge=0)


class PlateAnswerIn(BaseModel):
    """Optional body of Clear plate / Repeat: the defects travel with the answer."""

    defects: DefectsWriteIn | None = None
    # A card can sit in a chat while this printer completes another print. New
    # clients name the run they saw; old API callers retain current-hold behavior.
    expected_archive_id: int | None = Field(default=None, ge=1)
    # Returned with a newly-owned hold. Optional keeps old API clients and
    # ownerless gates usable; new clients send it to reject stale cards.
    expected_gate_token: str | None = Field(default=None, min_length=1, max_length=64)
    # «Repeat without order» (WS-13 E13 R11): the explicit choice, made before sending, to
    # print it again without the row's order. Clear plate ignores it.
    without_order: bool = False


class WaitingPrintOut(BaseModel):
    archive_id: int
    print_name: str | None
    status: str
    quantity: int
    defective_count: int
    gate_token: str | None = None
    # The order a «Repeat» would file the new print under — the held ROW's — and whether
    # it is still open (WS-13 E13 R11): the card offers «Repeat without order» from it.
    repeat_order_code: str | None = None
    repeat_order_open: bool | None = None
    parts: list[ArchivePartRow] = []
    # A calibration print's run (``archive_listing``): the gate is answered «plate clear» only — no
    # defects form, no Repeat, no archive link.
    calibration: bool = False
    # Nobody has recorded this print's result yet (``archive_outcome.is_unchecked``). Once somebody
    # has – beside the plate, in Archives, by the bot – the card says «Result recorded» and offers
    # no counters: a later change goes through the archive.
    outcome_unchecked: bool = False
