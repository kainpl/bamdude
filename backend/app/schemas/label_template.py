"""Request and response shapes for label templates.

The design itself is validated by ``services.label_template.LabelTemplateSpec``
rather than restated here — one definition of what an element is, so the editor,
the renderer and the API cannot disagree about it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from backend.app.schemas.not_null import IgnoresNullForRequiredColumns
from backend.app.services.label_template import LabelElement


class LabelTemplateIn(IgnoresNullForRequiredColumns):
    __orm_table__ = "label_templates"

    name: str = Field(min_length=1, max_length=120)
    #: One line saying what the label is for. Shown beside the name wherever a
    #: design is offered — the print dialog used to hard-code six of these.
    description: str = Field(default="", max_length=300)
    width_mm: float = Field(gt=0, le=500)
    height_mm: float = Field(gt=0, le=500)
    shape: str = "rect"
    #: ``driver`` (through the OS print driver, colour allowed) or ``thermal``
    #: (a one-bit label printer, where a colour element is refused rather than
    #: silently dropped). Defaults to driver — see m146.
    target: str = "driver"
    #: What the label is about – ``spool`` or ``order`` (G04 · N30); its text
    #: resolves in that subject's vocabulary. Omitted: a new design is a spool's,
    #: and a saved one keeps its own – a client that predates the field must not
    #: turn an order design into a spool one by saving it.
    subject: Literal["spool", "order"] | None = None
    elements: list[LabelElement] = Field(default_factory=list)


class LabelTemplateOut(BaseModel):
    id: int
    name: str
    description: str = ""
    width_mm: float
    height_mm: float
    shape: str
    target: str
    subject: str = "spool"
    elements: list[LabelElement]
    #: Present for the designs that shipped with BamDude. It resolves the names
    #: ``POST /inventory/labels`` accepts, and marks where a row came from.
    #:
    #: ⚠️ It no longer freezes the row — a seeded design is a starting point a
    #: person may redraw, which is why the editor offers every one of them.
    builtin_key: str | None
    is_builtin: bool
    created_at: datetime | None = None
    updated_at: datetime | None = None


class LabelSheetIn(BaseModel):
    """A page of stock: the paper, the grid, and nothing about the design.

    ⚠️ No reference to a template, for the same reason ``LabelSheetSpec`` has
    none: a sheet that held a design would make that design undeletable and weld
    one paper geometry to one layout forever.
    """

    name: str = Field(min_length=1, max_length=120)
    page_size: str = "A4"
    cell_width_mm: float = Field(gt=0)
    cell_height_mm: float = Field(gt=0)
    cols: int = Field(gt=0)
    rows: int = Field(gt=0)
    margin_top_mm: float = Field(default=0.0, ge=0)
    margin_left_mm: float = Field(default=0.0, ge=0)
    gap_x_mm: float = Field(default=0.0, ge=0)
    gap_y_mm: float = Field(default=0.0, ge=0)


class LabelSheetDraft(BaseModel):
    """A sheet as it stands in the editor mid-keystroke — possibly not a sheet yet.

    ⚠️ Deliberately unconstrained, and the counts are floats: this body is
    CHECKED, never saved, and a zero or a "3.5" has to arrive so the answer can
    say what is wrong with it. ``LabelSheetIn`` stays the only body a save takes.
    """

    name: str = ""
    page_size: str = "A4"
    cell_width_mm: float = 0.0
    cell_height_mm: float = 0.0
    cols: float = 0.0
    rows: float = 0.0
    margin_top_mm: float = 0.0
    margin_left_mm: float = 0.0
    gap_x_mm: float = 0.0
    gap_y_mm: float = 0.0


class LabelSheetCheck(BaseModel):
    #: Everything that stops this sheet being saved or printed, in the system's
    #: language. Empty is fine.
    problems: list[str] = Field(default_factory=list)


class LabelSheetPreviewRequest(BaseModel):
    """Lay a saved design onto an unsaved page geometry.

    ⚠️ The sheet travels in the body and the design by id, and the asymmetry is
    deliberate: the geometry is what you are editing, the design is what you are
    checking it against.
    """

    sheet: LabelSheetIn
    template_id: int


class LabelSheetOut(BaseModel):
    id: int
    name: str
    builtin_key: str | None
    page_size: str
    cell_width_mm: float
    cell_height_mm: float
    cols: int
    rows: int
    margin_top_mm: float
    margin_left_mm: float
    gap_x_mm: float
    gap_y_mm: float
    #: A geometry that shipped with BamDude. An ordinary row: it can be edited
    #: and deleted like any other.
    is_builtin: bool = False
    #: What about this grid does not fit its paper, in words. Empty is fine.
    overflow: list[str] = Field(default_factory=list)
    #: The designs that fit one cell of this sheet. ⚠️ The print dialog reads
    #: this instead of comparing sizes itself: the rule and its slack live in
    #: ``label_template.fits_within`` and nowhere else.
    fitting_design_ids: list[int] = Field(default_factory=list)


class LabelPreviewRequest(BaseModel):
    """Render a design that has not been saved.

    ⚠️ The template travels in the body rather than by id on purpose: dragging
    an element in the editor must not have to save anything, and the picture has
    to come from the renderer that will do the printing rather than from a
    second one drawn in the browser.
    """

    template: LabelTemplateIn
    #: Which spool to fill it in with. Omitted renders the placeholders' own
    #: examples, which is what an empty inventory has to offer.
    spool_id: int | None = None
    #: The device's resolution. 203 dpi is 8 dots per millimetre.
    dots_per_mm: float = Field(default=8.0, gt=0, le=40)
    #: The picture a DRIVER makes — the PDF page rasterised, colour block
    #: included — instead of the one-bit raster a thermal head prints. The
    #: editor asks for it when the design's target is a driver.
    colour: bool = False


class LabelTestPrintRequest(BaseModel):
    """Put the design currently on screen onto real stock.

    ⚠️ The template travels in the body, exactly as it does for the preview, and
    for the same reason: the point is to check a design *before* committing to
    it, which means before saving it.

    No spool is named. A test print is rendered from the placeholders' own
    examples — the same data the editor is previewing — so what comes out of the
    printer is what the screen was showing rather than a different label that
    happens to use the same design.
    """

    device_id: int
    template: LabelTemplateIn


__all__ = [
    "LabelPreviewRequest",
    "LabelTestPrintRequest",
    "LabelSheetOut",
    "LabelTemplateIn",
    "LabelTemplateOut",
]
