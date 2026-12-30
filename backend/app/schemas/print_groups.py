"""What of an order can be printed as one project (spec drukarmy-prepare §1–§2)."""

from typing import Literal

from pydantic import BaseModel

from backend.app.schemas.part_image import PartImageRef
from backend.app.schemas.product import PartPrintParams

#: ``loading`` · ``not_loaded`` (from DrukArmy) · ``hidden`` (the reader may not see it) · ``too_large`` (a STEP
#: file over the limit) · ``no_step`` (this server converts none).
FileProblem = Literal["loading", "not_loaded", "hidden", "too_large", "no_step"]
GroupState = Literal["no_plate", "assembled", "sliced"]


class PrintGroupFile(BaseModel):
    """A model a part is assembled of."""

    #: None beside every problem but the two of a STEP file.
    library_file_id: int | None = None
    #: None when the reader may not know it.
    name: str | None = None
    #: ``drukarmy_files.id``, of a file DrukArmy gave.
    drukarmy_file: int | None = None
    #: Copies of it per kit.
    count: int
    size: int | None = None
    problem: FileProblem | None = None
    #: DrukArmy has another version than the library.
    newer: bool = False
    #: What DrukArmy asks for it, when the product says otherwise.
    asked: PartPrintParams | None = None


class PrintGroupPart(BaseModel):
    part_id: int
    name: str
    #: The part's picture (spec part-thumbnails §11.3) – filled by ``part_images.fill`` after the answer is built.
    image: PartImageRef | None = None
    #: Copies per kit; on a parts line, the copies it wants.
    per: int
    #: Copies nobody has printed, is printing or has queued: the plan's own figure.
    left: int
    state: GroupState
    #: Beside ``no_plate``: it is made in these only, and the line takes none of them.
    wrong_material: list[str] = []
    files: list[PrintGroupFile]
    #: Files of it that get no copies: DrukArmy counts them otherwise than the order does.
    others: list[str] = []


class PrintGroupPlate(BaseModel):
    """A file that makes the group's parts already."""

    #: None with ``hidden``.
    library_file_id: int | None = None
    name: str | None = None
    hidden: bool = False
    state: Literal["assembled", "sliced"]
    #: part_id → copies.
    counts: dict[int, int]
    # --- it counts, and is not what was asked ---
    layer: float | None = None
    materials: list[str] = []
    #: Made of an earlier version of a model.
    outdated: bool = False


class PrintGroup(BaseModel):
    """Parts of one line that one project can hold: the same is asked for them all."""

    #: Stable while the parameters stay.
    key: str
    number: int
    #: None – nothing was said. Of a line with a material, only what all of them ask.
    params: PartPrintParams | None = None
    #: DrukArmy gave the infill's type as a number only.
    infill_unread: bool = False
    #: The worst of its parts.
    state: GroupState
    parts: list[PrintGroupPart]
    plates: list[PrintGroupPlate]


class LinePrintGroups(BaseModel):
    line_id: int
    product_id: int
    product_name: str
    #: The chosen options.
    variant: str | None = None
    mode: Literal["product", "parts"]
    material: str | None = None
    #: Whose the hidden files are, when somebody took them from DrukArmy.
    files_with: str | None = None
    groups: list[PrintGroup]
    #: Parts of the kit without a model to assemble.
    no_model: list[int]


class OrderPrintGroups(BaseModel):
    order_code: str
    active: bool
    lines: list[LinePrintGroups]
