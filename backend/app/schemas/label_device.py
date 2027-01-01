"""Request and response shapes for direct-to-device label printing."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from backend.app.schemas.not_null import IgnoresNullForRequiredColumns


class LabelSpoolEntry(BaseModel):
    """One spool to print.

    The same shape ``routes/labels.py`` already accepts, so the frontend
    forwards ``formatSpoolDisplayName`` output unchanged. Omitting it lets the
    server interpolate the naming setting itself.
    """

    id: int
    display_name: str | None = None


class LabelJobCreate(BaseModel):
    device_id: int
    spools: list[LabelSpoolEntry] = Field(..., min_length=1, max_length=100)
    #: Which design. Omitted, the server picks the one that fits the loaded
    #: cassette — and refuses if nothing does, rather than guessing a size.
    template_id: int | None = None
    copies: int = Field(1, ge=1, le=20)


class LabelJobPreview(BaseModel):
    device_id: int
    spool: LabelSpoolEntry
    template_id: int | None = None


class LabelJobOut(BaseModel):
    id: int
    device_id: int
    spool_id: int | None
    #: The order an order label was drawn for (G04 · N30).
    project_id: int | None = None
    template_id: int | None
    width_mm: float
    height_mm: float
    copies: int
    status: str
    attempts: int
    error: str | None
    claimed_at: datetime | None
    created_at: datetime | None = None


class LabelDeviceOut(BaseModel):
    id: int
    installation_id: str
    driver: str
    model: str | None
    protocol_version: int | None
    transport: str | None
    address: str | None
    name: str | None
    enabled: bool
    density: int
    app_version: str | None
    last_seen_at: datetime | None
    cassette_barcode: str | None
    cassette_width_mm: float | None
    cassette_height_mm: float | None
    paper_state: int | None
    power_level: int | None
    printer_reachable: bool
    #: The resolution it prints at (m305).
    dots_per_mm: float = 8.0
    #: A network printer's tape (``label_printers.brother_ql_media.TAPES``); None for a bridge.
    media: str | None = None
    #: Reached by the server over the network, not through a bridge (upstream #3612).
    network: bool = False
    #: How many of its jobs are still waiting. The one number somebody looking
    #: at a device list actually wants.
    queued: int = 0
    #: The designs that fit the stock this printer says is loaded — the same
    #: ``fits_within`` a print is refused by. ``None`` when it has reported no
    #: cassette: such a printer is not judged, which is not "nothing fits".
    fitting_design_ids: list[int] | None = None


class LabelDeviceUpdate(IgnoresNullForRequiredColumns):
    """What a person may change about a device. Everything else is reported.

    ``address``, ``model`` and ``media`` belong to a network printer only (a bridge
    reports its own); null in them is "not sent" — a network printer cannot lose them.
    """

    __orm_table__ = "label_devices"

    name: str | None = None
    enabled: bool | None = None
    density: int | None = Field(default=None, ge=1, le=5)
    address: str | None = Field(default=None, max_length=128)
    model: str | None = Field(default=None, max_length=64)
    media: str | None = Field(default=None, max_length=16)


class LabelNetworkDeviceCreate(BaseModel):
    """A label printer on the farm's network, added by a person (upstream #3612).

    ``address`` is ``host`` or ``host:port`` (9100 when no port is given).
    """

    name: str | None = Field(default=None, max_length=128)
    address: str = Field(min_length=1, max_length=128)
    model: str = Field(min_length=1, max_length=64)
    media: str = Field(min_length=1, max_length=16)


class LabelNetworkMedia(BaseModel):
    id: str
    die_cut: bool
    tape_mm: int
    length_mm: int | None
    printable_width_mm: float
    printable_length_mm: float | None


class LabelNetworkOptions(BaseModel):
    """What the form for a network printer offers."""

    models: list[str]
    media: list[LabelNetworkMedia]
    default_port: int


class LabelCassetteReport(BaseModel):
    """What the printer says is loaded. The barcode is all it knows."""

    barcode: str | None = None


class LabelDeviceReport(BaseModel):
    """One poll from a bridge: who it is and what it can see.

    Everything here is the device's word about itself. The two fields a person
    owns — whether it is adopted and what it is called — are deliberately absent:
    a bridge that could set ``enabled`` would be adopting itself.
    """

    sheet: str | None = None
    printable_width_mm: float | None = Field(None, ge=90, le=430)
    printable_height_mm: float | None = Field(None, ge=90, le=430)
    installation_id: str = Field(min_length=1, max_length=64)
    driver: str = "niimbot"
    model: str | None = None
    protocol_version: int | None = None
    #: The print head's resolution (bridges after 0.2.3). None: an older bridge, or a
    #: printer that did not answer – see ``label_dispatch.reported_dots_per_mm``.
    dpi: int | None = Field(default=None, ge=100, le=1200)
    transport: str | None = None
    address: str | None = None
    app_version: str | None = None
    #: 0 means the printer says it has no paper. ⚠️ None means it did not say,
    #: which is not the same thing and must not stop a job.
    paper_state: int | None = None
    power_level: int | None = None
    printer_reachable: bool = False
    cassette: LabelCassetteReport | None = None


class LabelJobHandout(BaseModel):
    """A claimed job, on its way to the printer."""

    job_id: int
    image_png: str
    width_px: int
    height_px: int
    width_mm: float
    height_mm: float
    copies: int
    density: int


class LabelJobResult(BaseModel):
    ok: bool
    error: str | None = Field(default=None, max_length=500)


class LabelCassetteIn(BaseModel):
    width_mm: float = Field(gt=0, le=500)
    height_mm: float = Field(gt=0, le=500)
    name: str | None = Field(default=None, max_length=128)


class LabelCassetteOut(BaseModel):
    id: int
    barcode: str
    width_mm: float
    height_mm: float
    name: str | None


__all__ = [
    "LabelCassetteIn",
    "LabelCassetteReport",
    "LabelCassetteOut",
    "LabelDeviceOut",
    "LabelDeviceReport",
    "LabelDeviceUpdate",
    "LabelJobCreate",
    "LabelJobHandout",
    "LabelJobOut",
    "LabelJobResult",
    "LabelJobPreview",
    "LabelNetworkDeviceCreate",
    "LabelNetworkMedia",
    "LabelNetworkOptions",
    "LabelSpoolEntry",
]
