"""Two products become one (spec workshop-product-merge): what a person answers, and what they are shown."""

from __future__ import annotations

from pydantic import BaseModel, Field

from backend.app.schemas.part_image import PartImageRef


class MergeTo(BaseModel):
    """What something becomes: one the other product has, or – ``to`` left out – a new one called ``name``."""

    to: int | None = None
    name: str | None = Field(default=None, max_length=128)


class MergeAnswers(BaseModel):
    """The answers of a person. What is left out was not answered: BamDude's own suggestion stands.

    The numbers are of the products as they are; *the second* is the one that goes.
    """

    groups: dict[int, MergeTo] = {}  # the second's group → a group of the first
    options: dict[int, MergeTo] = {}  # the second's option → an option of that group
    standing: dict[int, MergeTo] = {}  # a group only the first has → which of its options all of the second is
    first_as: dict[int, MergeTo] = {}  # a group of the second that becomes new → which option all of the first is
    parts: dict[int, int | None] = {}  # the second's part → the first's; None – a new one
    first_only: dict[int, bool] = {}  # a part only the first has → does it enter the new options


class MergeRequest(BaseModel):
    """``source_id`` – the product that goes; the one in the address stays."""

    source_id: int
    answers: MergeAnswers = Field(default_factory=MergeAnswers)


class MergeConfirm(MergeRequest):
    """``revision`` – of the preview a person has seen with these very answers."""

    revision: str = Field(max_length=64)


class MergeOptionOut(BaseModel):
    id: int
    name: str


class MergeGroupOut(MergeOptionOut):
    options: list[MergeOptionOut]


class MergePartOut(BaseModel):
    id: int
    name: str
    kind: str
    qty_per_unit: int
    ignored: bool
    image: PartImageRef | None = None


class MergeProductOut(BaseModel):
    id: int
    code: str
    name: str
    status: str
    catalogue: bool
    #: Those with options: a group without them is in no combination.
    groups: list[MergeGroupOut]
    parts: list[MergePartOut]


class MergeProblemOut(BaseModel):
    """What a person can put right, by the field it is about: ``standing:11``."""

    code: str
    field: str


class MergeRefusalOut(BaseModel):
    code: str
    message: str


class MergeChoiceOut(BaseModel):
    group: str
    option: str


class MergeTakenOut(BaseModel):
    """PrintArmy's number of a take, and what its order will ask for once both products are one, by how many
    lines."""

    taken: int
    ordered: int
    lines: int


class MergeOrderOut(BaseModel):
    """A line of the second product. ``after`` – None while the answers do not say it yet."""

    project_id: int
    code: str
    name: str
    line_id: int
    mode: str
    quantity: int
    before: list[MergeChoiceOut]
    after: list[MergeChoiceOut] | None
    #: The order's working plan will ask to look at an entry again.
    plan_review: bool
    asks_taken: MergeTakenOut | None


class MergeOrderAskOut(BaseModel):
    """An order without the second product whose take was made for it."""

    project_id: int
    code: str
    name: str
    asks_taken: MergeTakenOut


class MergeStockOut(BaseModel):
    """A finished-goods position of the second product."""

    id: int
    code: str
    on_hand: int
    before: list[MergeChoiceOut]
    after: list[MergeChoiceOut] | None


class MergePartStockOut(BaseModel):
    """A part of both products: the two balances add up. The number is the first's part."""

    part_id: int
    name: str
    first: int
    second: int


class MergeSkuOut(BaseModel):
    """A SKU of the second. ``before`` empty – its own; ``after`` empty – the first's own, None – it goes."""

    sku: str
    before: list[MergeChoiceOut]
    after: list[MergeChoiceOut] | None
    reason: str | None


class MergeFilesOut(BaseModel):
    added: int
    shared: int
    folders: int


class MergeCardOut(BaseModel):
    """``filled`` – the first's empty fields; ``dropped`` – what of the second goes for good."""

    filled: list[str]
    dropped: list[str]
    notes_added: bool
    attachments: int
    #: The second's pictures and documents that are not on the disk: nothing can take them along.
    missing: int


class MergePairOut(BaseModel):
    """A part of both: ``filled`` – what it takes of the second's; ``dropped`` – what of that one goes for good.
    The number and the name are the first's part."""

    part_id: int
    part: str
    filled: list[str]
    dropped: list[str]


class MergeWhereOut(BaseModel):
    group: str
    options: list[str]


class MergeDifferenceOut(BaseModel):
    """What a new order gets otherwise than before (``product_merge_plan.Difference``)."""

    kind: str
    part_id: int | None
    part: str | None
    group: str | None
    option: str | None
    where: list[MergeWhereOut]
    was: float | None
    will: float | None
    reason: str | None


class MergePreview(BaseModel):
    """What the merge will do. Orders and stock are None for who may not see them, with how many there are."""

    first: MergeProductOut
    second: MergeProductOut
    answers: MergeAnswers
    because: dict[str, str]
    asked: dict[str, list[int]]
    #: The second's part → the first's it cannot be told apart from: an object has one name.
    forced: dict[int, int]
    problems: list[MergeProblemOut]
    refusals: list[MergeRefusalOut]
    orders_count: int
    orders: list[MergeOrderOut] | None
    takes: list[MergeOrderAskOut] | None
    stock_count: int
    stock: list[MergeStockOut] | None
    parts_stock: list[MergePartStockOut] | None
    skus: list[MergeSkuOut]
    #: The first's own SKU, when the second's variants without one will read as it.
    reads_as: str | None
    files: MergeFilesOut
    card: MergeCardOut
    #: The parts of both that take or lose something.
    pairs: list[MergePairOut]
    differences: list[MergeDifferenceOut]
    #: The rights the reader lacks.
    needs: list[str]
    can_merge: bool
    revision: str
