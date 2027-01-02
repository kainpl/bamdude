"""Schemas for a person's DrukArmy connection and the print requests it shows."""

from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.app.schemas.product import PartPrintParams


class DrukArmyPairing(BaseModel):
    """What the person needs to approve the connection. The device code stays on the server.

    ``expires_in``: seconds left at this answer, not a moment -- the browser's clock may be wrong.
    """

    user_code: str
    verification_uri: str
    expires_in: int


class DrukArmyStatus(BaseModel):
    """What BamDude has stored; never a token.

    ``ended``: there was a connection and DrukArmy no longer accepts it; ``name`` says whose.
    ``pairing_expired``: the last code ran out unseen; the next poll says so and removes it.
    ``name``: the nickname, or the account's code without one; None until it was read.
    """

    connected: bool
    ended: bool
    name: str | None = None
    code: str | None = None
    connected_at: datetime | None = None
    valid_until: datetime | None = None
    pairing: DrukArmyPairing | None = None
    pairing_expired: bool = False
    #: After a restore BamDude asks DrukArmy nothing by itself until an administrator lets it go on.
    sync_held: bool = False


class DrukArmyPollResponse(BaseModel):
    status: Literal["authorization_pending", "access_denied", "expired_token", "invalid_scope", "complete"]


class DrukArmyDisconnectResponse(BaseModel):
    """``revoked``: DrukArmy confirmed it. When it did not, BamDude has still forgotten the
    connection, and the person removes it in their DrukArmy account."""

    success: bool = True
    revoked: bool


class DrukArmyFolderSetting(BaseModel):
    """Where this person's DrukArmy files go: a private folder of their own, the farm's shared one, or
    one they picked. ``path``: the way to it; None when the person does not reach it any more."""

    kind: Literal["own", "shared", "picked"]
    folder_id: int | None
    path: str | None


class DrukArmyFolderChoice(BaseModel):
    kind: Literal["own", "shared", "picked"]
    folder_id: int | None = None

    @model_validator(mode="after")
    def _picked_names_a_folder(self) -> Self:
        if self.kind == "picked" and self.folder_id is None:
            raise ValueError("Choose a folder.")
        return self


# --- Taking one --------------------------------------------------------------


class DrukArmyLinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_id: int = Field(gt=0)
    line_id: int = Field(gt=0)
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0)
    issued: int = Field(ge=0)
    request_id: int = Field(gt=0)
    reserved: int = Field(gt=0)
    shipped: int = Field(ge=0)


class DrukArmyOrderIn(BaseModel):
    """What the order's line says besides the take itself. ``material`` is the farm's word, ``material_name``
    PrintArmy's own for the same: the files name theirs so. ``separate_product`` – make a product of its own,
    though one here has PrintArmy's code as its SKU already (``DrukArmyKnownProduct``)."""

    material: str | None = Field(None, max_length=50)
    material_name: str | None = Field(None, max_length=100)
    color: str | None = Field(None, max_length=64)
    separate_product: bool = False


class DrukArmyKnownProduct(BaseModel):
    """The Workshop's product a take of the code goes into. ``linked`` – an earlier take went there, so it is
    no question any more; else it is known by its SKU alone."""

    id: int
    name: str
    linked: bool


class DrukArmyTakeIn(DrukArmyOrderIn):
    """``known`` – the takes of this request the person was told of (``already``) and takes more beside."""

    quantity: int = Field(ge=1, le=100_000)
    known: list[int] = Field([], max_length=1000)


class DrukArmyOwnTake(BaseModel):
    """``project_id`` – its order; None – it has no live one."""

    take_id: int
    reserved: int
    shipped: int
    project_id: int | None


class DrukArmyTakeOut(BaseModel):
    """``taken``: PrintArmy gave it and the order was not made, ``reason`` says why. ``lost``: PrintArmy
    did not answer, and it is not known whether there is a take. ``already``: nothing was taken, for the
    person has ``own`` takes of the request the page did not name, the newest first."""

    state: Literal["ordered", "taken", "lost", "already"]
    take_id: int | None = None
    project_id: int | None = None
    reason: str | None = None
    own: list[DrukArmyOwnTake] = []


# --- Print requests ----------------------------------------------------------
#
# Everything here is DrukArmy's, read leniently: a field that is missing or of another kind is
# None or empty. The recipient's address is NOT among the fields, on purpose.


class DrukArmySection(StrEnum):
    ENGINEERING = "engineering"
    MEDICAL = "medical"
    MOCKUPS = "mockups"
    INTERNATIONAL = "international"
    QUALITY = "quality"


class DrukArmySearch(BaseModel):
    """What to look for. Only these values are ever sent on to DrukArmy."""

    model_config = ConfigDict(frozen=True)

    section: DrukArmySection = DrukArmySection.ENGINEERING
    page: int = Field(1, ge=1, le=10000)
    q: str = Field("", max_length=200)
    # ``progress`` is how many are left to take.
    sort: Literal["priority", "created_at", "progress", "deadline_date"] = "priority"
    descending: bool = True
    # The requests addressed to the person's groups or printers.
    for_me: bool = False
    material: list[Annotated[int, Field(ge=0)]] = Field([], max_length=50)
    difficulty: list[Literal["unknown", "easy", "normal", "hard"]] = []
    nozzle: list[Literal["0.2", "0.4", "0.6", "0.8"]] = []
    color: list[
        Literal[
            "any",
            "dark",
            "light",
            "white",
            "black",
            "transparent",
            "khaky",
            "green",
            "brown",
            "blue",
            "light_blue",
            "red",
            "yellow",
            "orange",
            "purple",
            "gray",
            "indesc",
        ]
    ] = []
    region: list[Annotated[str, Field(max_length=100)]] = Field([], max_length=50)
    quality_passed: bool = False
    no_post_processing: bool = False
    size_min: int | None = Field(None, ge=0, le=10000)
    size_max: int | None = Field(None, ge=0, le=10000)
    # Grams: what the whole minimum batch may weigh.
    batch_weight_max: int | None = Field(None, ge=1, le=1_000_000)
    # Models of printers: what fits the largest of them.
    printer_model: list[Annotated[str, Field(max_length=50)]] = Field([], max_length=50)


class DrukArmyText(BaseModel):
    """One text in the languages DrukArmy keeps; the page shows the reader's, or the other."""

    uk: str | None = None
    en: str | None = None


class DrukArmyOption(BaseModel):
    """What this variant of the product is: "Colour -- black"."""

    name: DrukArmyText
    value: DrukArmyText


class DrukArmyRequest(BaseModel):
    """A request as the list shows it. Weights are grams of one product, sizes are millimetres."""

    id: int
    code: str | None = None
    name: DrukArmyText
    category: str | None = None
    # A key for ``GET /drukarmy/pictures/{key}``.
    picture: str | None = None
    options: list[DrukArmyOption] = []
    priority: str | None = None  # low / medium / high / urgent
    highlight: str | None = None  # normal / green / orange / red
    difficulty: str | None = None  # unknown / easy / normal / hard
    for_experienced: bool = False
    optimized: bool = False
    has_check_video: bool = False
    post_processing: bool = False
    plastic_return: bool = False
    quantity: int | None = None
    minimum: int | None = None
    # Each includes the next: what is shipped was printed, what is printed was reserved.
    reserved: int = 0
    printed: int = 0
    shipped: int = 0
    # The day they would like it by: a guide, not a limit.
    deadline: date | None = None
    created_at: datetime | None = None
    region: str | None = None
    locality: str | None = None
    country: str | None = None
    weight: float | None = None
    width: int | None = None
    length: int | None = None
    height: int | None = None
    colors: list[str] = []
    nozzles: list[str] = []
    materials: list[str] = []
    supports: bool | None = None
    # The requester's words, without markup.
    note: DrukArmyText


class DrukArmyRequestPage(BaseModel):
    items: list[DrukArmyRequest]
    total: int
    page: int
    pages: int


class DrukArmyPicture(BaseModel):
    """Keys for ``GET /drukarmy/pictures/{key}``."""

    small: str
    large: str


class DrukArmyFile(BaseModel):
    """An instruction, opened from DrukArmy by the person's browser."""

    name: str
    size: int | None = None
    url: str


class DrukArmyRequestDetail(DrukArmyRequest):
    """``*_html`` is DrukArmy's markup as it came: the page cleans it before showing it."""

    pictures: list[DrukArmyPicture] = []
    files: list[DrukArmyFile] = []
    description_html: DrukArmyText
    product_html: DrukArmyText
    contribution_html: DrukArmyText
    post_processing_html: DrukArmyText
    variant_html: DrukArmyText
    supports_weight: float | None = None
    infill: str | None = None
    infill_type: DrukArmyText
    layer_height: str | None = None
    walls: str | None = None
    top_layers: str | None = None
    bottom_layers: str | None = None


class DrukArmyMaterial(BaseModel):
    id: int
    name: str
    count: int | None = None


class DrukArmyRequestFilters(BaseModel):
    materials: list[DrukArmyMaterial]
    regions: list[str]
    # Requests in each section; a section without a number is not in it.
    counts: dict[DrukArmySection, int]


class DrukArmyVideo(BaseModel):
    """What a photo has no need to say."""

    state: Literal["processing", "ready", "failed"]
    seconds: int | None
    #: How much of it is processed; None – it waits for its turn, or is not being processed.
    percent: int | None
    #: Why it was not made.
    failure: str | None


class DrukArmyPhotoOut(BaseModel):
    """A photo or a video of what was printed for an order; the file itself is at ``/drukarmy/photos/{id}``."""

    id: int
    name: str | None
    width: int
    height: int
    #: The report it goes with; None – no parcel yet.
    report_id: int | None
    #: The test print it goes with.
    sample_id: int | None
    #: DrukArmy has it, as a file of that test print.
    arrived: bool
    #: False while that report or that test print is on its way.
    removable: bool
    #: None – a photo.
    video: DrukArmyVideo | None
    created_at: datetime


class DrukArmyReason(BaseModel):
    """Why a test print was returned, and where DrukArmy writes how to put it right."""

    text: DrukArmyText
    article: DrukArmyText


class DrukArmySampleOut(BaseModel):
    """One test print of an order: what was sent, how far it is, and what the curator said of it."""

    id: int
    state: Literal["waiting", "refused", "there", "ended"]
    created_at: datetime
    created_by: str | None
    minutes: int | None
    comment: str
    #: With those that did not go: they are not ``arrived``.
    files: list[DrukArmyPhotoOut]
    #: What of it is being sent now; of photos – which of how many. ``answer`` – nothing: whether the last file got
    #: there is not known yet.
    going: Literal["fields", "video", "photo", "answer"] | None
    number: int | None
    of: int | None
    waits_for_video: bool
    reason: str | None
    verdict: Literal["accepted", "rejected"] | None
    reasons: list[DrukArmyReason]
    words: str | None
    answered_at: datetime | None
    actions: list[Literal["retry", "change", "drop"]]


class DrukArmyCheck(BaseModel):
    """Where the quality check of an order's take stands, as it was last read."""

    #: Whose turn it is: ``needed`` and ``rejected`` – the maker's, ``curator`` – the curator's. ``over`` – the
    #: take ended, and only the tries are left to look at.
    state: Literal["needed", "going", "curator", "rejected", "accepted", "over"]
    #: What the curator looks at, however it got there; a kit they returned is not counted.
    photos_there: int
    videos_there: int
    #: Of a take that is returned; an older refusal is with its own try.
    reasons: list[DrukArmyReason]
    words: str | None
    #: The product itself is passed already: a returned take of it opens with one photo.
    passed: bool
    #: The curator has shown what is looked at.
    has_video: bool
    #: How many photos a new test print needs; 1 – one file of any kind.
    at_least: int
    #: The one the state is about: on its way, before the curator, or answered last.
    sample: DrukArmySampleOut | None
    earlier: list[DrukArmySampleOut]
    #: ``full`` – the order has as many as may wait; ``unavailable`` – the server cannot make them.
    videos: Literal["yes", "full", "unavailable"]
    actions: list[Literal["send", "more"]]


class DrukArmyNoteRef(BaseModel):
    issue_id: int
    issue_code: str


class DrukArmyAskedReport(BaseModel):
    """A report on DrukArmy's site that may be of a dispatch note here, as a person would know it there."""

    number: int
    code: str | None = None
    waybill: str | None = None
    made_at: datetime | None = None


class DrukArmyShipment(BaseModel):
    """One parcel of a take: a dispatch note with the report it has, if any, or a report made on DrukArmy's site
    (``issue_id`` is None). What may be done about it is said here, for this reader."""

    report_id: int | None = None
    issue_id: int | None = None
    issue_code: str | None = None
    quantity: int
    #: Its maker changed it on the site; None – the same.
    quantity_there: int | None = None
    #: DrukArmy's own number of the report.
    code: str | None = None
    method: str | None = None  # np / datn, or another of theirs
    comment: str | None = None
    #: The dispatch note's.
    waybill: str | None = None
    #: The report's, where it is another one.
    waybill_there: str | None = None
    #: Where the parcel is and what the recipient made of it, in DrukArmy's words.
    parcel: str | None = None
    quality: str | None = None
    rejected: int = 0
    #: ``none`` – nobody reported it; ``waiting`` – it goes by itself; ``asking`` – is it ``asks``?; ``refused``.
    state: Literal["none", "waiting", "asking", "refused", "there"]
    waiting_for_waybill: bool = False
    #: Why it does not go; of one that is there – why its waybill was not accepted.
    reason: str | None = None
    #: The report on the site that may be this one.
    asks: DrukArmyAskedReport | None = None
    photos: list[DrukArmyPhotoOut] = []
    #: Of a report made on the site: the notes without a report that may be it.
    may_be: list[DrukArmyNoteRef] = []
    actions: list[Literal["report", "waybill", "change", "retry", "without_waybill", "drop", "answer", "issue", "note"]]


class DrukArmyShipping(BaseModel):
    """What the window that issues the goods starts from."""

    #: Why no report can be written now; None – one can.
    why_not: Literal["not_accepted", "not_connected"] | None
    #: The take was cancelled: a report is accepted all the same.
    cancelled: bool
    #: This person's last way of sending.
    method: Literal["np", "datn"]
    #: The product whose units are reported; None – it cannot be told.
    product_id: int | None
    #: DrukArmy's own code of it, for the words on the parcel.
    product_code: str | None


class DrukArmyRecipient(BaseModel):
    """Who a parcel goes to, as DrukArmy says it: read for the window that asks, and stored nowhere."""

    name: str | None = None
    phone: str | None = None
    #: Called as the farm calls it.
    delivery_method: str | None = None
    delivery_details: str | None = None
    #: Directory hints for this window only. Never copy them into a dispatch note.
    request_id: int | None = None
    product_code: str | None = None
    locality: str | None = None
    region: str | None = None
    np_branch: str | None = None
    #: Whole, what a field of the dispatch note cannot hold, and the recipient's remark.
    rest: str | None = None


class DrukArmyHeld(BaseModel):
    """A part that stands in a ready 3MF."""

    name: str
    #: For one unit.
    count: int
    #: The list has its model too, and that one says how many are needed.
    by_model: bool = False


class DrukArmyOrderFile(BaseModel):
    """A file one unit is printed from, as it stands in its taker's library."""

    #: ``PrintGroupFile.drukarmy_file`` of the print group it stands in.
    id: int
    name: str
    qty: int
    state: str  # waiting / loading / ready / failed / withheld; unknown – the taker's account is gone
    #: Beside ``ready``: why DrukArmy's newer version was not loaded, or cannot be.
    error: str | None = None
    #: DrukArmy has another version than the library.
    newer: bool = False
    #: That one is on its way.
    updating: bool = False
    #: None too when the reader may not see it.
    library_file_id: int | None = None
    params: PartPrintParams | None = None
    #: Of a ready 3MF, how the order is made of it: ``waits`` for the file, ``held`` – the file is here, and the line
    #: takes no other kit now; by its ``parts``; or as the one part it was taken for – a person ``changed`` that part,
    #: units of the line have ``moved`` already, or it was ``unread``. ``unread`` too when it is the version that is
    #: here now: the order has the parts of the one before.
    parts: Literal["waits", "held", "parts", "changed", "moved", "unread"] | None = None
    contents: list[DrukArmyHeld] | None = None
    #: The file before it that holds the same: this one adds nothing.
    same_as: str | None = None
    #: The list has none of it any more.
    left: bool = False


class DrukArmyAsk(BaseModel):
    """What a person decides between two quantities, in the order's units."""

    #: How it came to it: ``drukarmy_quantity``'s reasons; ``trouble`` – the line refused theirs; and of a take
    #: that is over or an order that is: ``cancelled``, ``nothing_left``, ``reopen``; ``left`` – the order is
    #: completed, and less went there than was taken.
    why: Literal[
        "both",
        "lines",
        "unsure",
        "closes",
        "finished",
        "zero",
        "trouble",
        "cancelled",
        "nothing_left",
        "reopen",
        "left",
    ]
    #: What DrukArmy asks of the order.
    theirs: int
    #: The order's quantity may be sent there; False – only giving the take back does it.
    keep: bool
    #: What DrukArmy's quantity makes of the line; None – which line, or whether, is the person's to say.
    adopt: int | None
    #: The request has its makers: the number is added to the take, and it stays over there.
    stays_closed: bool = False
    #: Of a completed order: the take may be closed with what was shipped (``now``), or once its parcels on
    #: their way are there (``waits``); None – only giving it back closes it.
    close: Literal["now", "waits"] | None = None


class DrukArmyRestore(BaseModel):
    """What bringing a cancelled take back makes of it."""

    #: The order's quantity, as DrukArmy will count it.
    quantity: int
    #: In work again; or, with the request full, a fulfilled one that takes the rest all the same.
    then: Literal["work", "closed"]


class DrukArmyClose(BaseModel):
    """The two numbers are the ones the page showed: with others nothing is done."""

    reserved: int
    shipped: int


class DrukArmyBringBack(BaseModel):
    """The order's quantity as the page showed it."""

    ours: int


class DrukArmyDecision(BaseModel):
    """The two numbers are the ones the page showed: with others nothing is done."""

    side: Literal["here", "there"]
    ours: int
    theirs: int


class DrukArmyOrderTake(BaseModel):
    """How the take of an order stood at DrukArmy when it was last read, and the order beside it."""

    take_id: int
    state: str  # application / accepted / rejected – in work; fulfilled / cancelled – over
    reserved: int
    printed: int
    shipped: int
    read_at: datetime | None
    #: What the order's lines ask for; None – no line of the take's product is left.
    ours: int | None
    #: Why the order asks for more than DrukArmy (defects, which nobody prints again) or, below zero, for
    #: less (what went out before the order was made).
    correction: int
    ask: DrukArmyAsk | None
    #: The number on its way to DrukArmy, its own.
    sending: int | None
    #: DrukArmy did not answer when it was asked last. BamDude asks again by itself.
    no_answer: bool = False
    #: Why a side did not take the other's number.
    trouble: str | None
    #: The day after which DrukArmy cancels a take nobody seems to work on.
    cancels_on: date | None
    #: BamDude can reach DrukArmy for who took it.
    connected: bool
    #: It is not over, and this person may give it back.
    can_refuse: bool
    #: It was cancelled, the order is not, and this person may bring it back.
    restore: DrukArmyRestore | None = None


class DrukArmyChangesLine(BaseModel):
    """How DrukArmy's list of files differs from the order's now: how many changes of each kind."""

    added: int
    removed: int
    count: int
    params: int
    contents: int
    #: And how many files they are of.
    files: int
    #: Its person has looked at them all and left the order as it is.
    settled: bool
    #: DrukArmy shows the list to who took the request: the window is theirs.
    can_open: bool


class DrukArmyParamsChange(BaseModel):
    was: PartPrintParams | None
    now: PartPrintParams | None


class DrukArmyContentsChange(BaseModel):
    """What stands on the plates of a ready 3MF, ``[[name, copies], …]``."""

    was: list[tuple[str, int]]
    now: list[tuple[str, int]]


class DrukArmyFileChange(BaseModel):
    """One change of a request's list of files beside the order."""

    id: str
    kind: Literal["added", "removed", "count", "params", "contents"]
    name: str
    #: How many of the file one unit takes, in the order and at DrukArmy.
    was: int | None = None
    now: int | None = None
    params: DrukArmyParamsChange | None = None
    contents: DrukArmyContentsChange | None = None
    #: The order's own count of the part, when a person changed it.
    ours: int | None = None
    #: Offered with a tick.
    ticked: bool
    #: Why it cannot be ticked: nothing to print would be left in the order.
    locked: Literal["last_part"] | None = None


class DrukArmyMovedLine(BaseModel):
    """Units of the line have moved already, so it is made of what they were."""

    issued: int
    #: Finished, and on the shelf for the order.
    ready: int
    left: int
    #: The request can be taken once more.
    open: bool


class DrukArmySurplus(BaseModel):
    name: str
    count: int


class DrukArmyFileResult(BaseModel):
    """What the ticks would make of the order."""

    #: How many units its prints and its stock make, now and then.
    before: int
    after: int
    #: The printed number at DrukArmy, when it would become another by them.
    printed: int | None = None
    #: The parts there would not be enough of for the units there are now.
    missing: list[str]
    #: Printed for the order, and needed no more.
    surplus: list[DrukArmySurplus]


class DrukArmyFileChanges(BaseModel):
    """How a request's list of files differs from the order now, and what the offered ticks would do."""

    #: What of the list, and what of the order and its product, was compared.
    digest: str
    base: str
    changes: list[DrukArmyFileChange]
    moved: DrukArmyMovedLine | None = None
    #: None – there is nothing to apply, the order is ``moved``, or the line refuses the offered ticks: a preview of
    #: them says why.
    result: DrukArmyFileResult | None = None


class DrukArmyFileChoice(BaseModel):
    """The changes a person ticked, of those they were shown."""

    digest: str = Field(max_length=64)
    base: str = Field(max_length=64)
    ticked: list[Annotated[str, Field(max_length=64)]] = Field(max_length=2000)


class DrukArmyOrder(BaseModel):
    """What an order knows of the request it was made of."""

    request_id: int
    url: str
    options: list[DrukArmyOption]
    taken_by: str | None
    mine: bool
    #: The line the take has made; None – it is gone.
    line_id: int | None = None
    take: DrukArmyOrderTake
    files: list[DrukArmyOrderFile]
    #: ``{"code", …}`` – what the person should know about how the order was made.
    notes: list[dict[str, Any]]
    #: None – the lists agree, or the order follows the list no more.
    changes: DrukArmyChangesLine | None = None
    #: Something is missing, and this person may ask for it again.
    can_retry: bool
    #: DrukArmy has another version of something, and this person may ask for it.
    can_update: bool
    sync_held: bool
    #: The take on DrukArmy's site, which shows it to its maker only.
    take_url: str | None = None
    shipments: list[DrukArmyShipment] = []
    #: The photos and videos that belong to no parcel and no test print yet.
    photos: list[DrukArmyPhotoOut] = []
    #: None – nobody checks this take, or it was checked without anything from here.
    check: DrukArmyCheck | None = None
    #: None – the reader may not issue the order's goods.
    shipping: DrukArmyShipping | None = None


class DrukArmyUnorderedTake(BaseModel):
    """A take with no order here, and something left to ship or a report that did not go yet."""

    take_id: int
    request_id: int
    code: str
    name: DrukArmyText
    options: list[DrukArmyOption]
    reserved: int
    shipped: int
    minimum: int | None
    deadline: date | None
    materials: list[str]
    #: Something is left of it, and no report on its way stands in the way of a new order.
    can_order: bool
    #: Something is left of it to give back.
    can_refuse: bool
    #: The reports that did not go yet.
    shipments: list[DrukArmyShipment] = []
