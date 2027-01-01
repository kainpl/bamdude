"""What BamDude keeps of the DrukArmy requests its people took (spec drukarmy-orders).

DrukArmy is the source; these rows are the links between its things and the Workshop's:

- a *take* (their ``fulfillment request``) and the order made of it. The row is written before
  DrukArmy is asked, so a lost answer leaves something to look for, and it outlives its order: a
  take whose order was deleted here is still taken there;
- a *product*, its *variants* and *files*, found by DrukArmy's own keys, never by a name a person
  can change here;
- a person's *copy* of a file in the library, and the *folders* the copies lie in;
- a parcel's *report* and the *photos* of the batch (spec drukarmy-shipping);
- a test print, the *sample* its curator looks at, with its photos and video (spec drukarmy-quality).

Each table has one writer (``tests/unit/test_drukarmy_tables_have_one_writer.py``), which also
clears the links when the other side is deleted: SQLite runs no foreign key action and may hand
the number out again. Nothing here holds an address, a phone or a signed link.
"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base
from backend.app.models.finished_stock import utcnow
from backend.app.models.stock_issue import WAYBILL_MAX


class DrukArmySettings(Base):
    """Where one person's files go; no row – their own folder."""

    __tablename__ = "drukarmy_settings"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    #: ``own`` · ``shared`` · ``picked``. ``folder_id`` is the folder itself: of the first two once it was
    #: found or made, so that a renamed one is still the same.
    folder_kind: Mapped[str] = mapped_column(String(8), nullable=False, default="own")
    folder_id: Mapped[int | None] = mapped_column(ForeignKey("library_folders.id", ondelete="SET NULL"), nullable=True)


class DrukArmyProduct(Base):
    """A DrukArmy product and the Workshop's product made of it."""

    __tablename__ = "drukarmy_products"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    product_id: Mapped[int | None] = mapped_column(
        ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: The variant group that stands for DrukArmy's variants.
    group_id: Mapped[int | None] = mapped_column(
        ForeignKey("product_variant_groups.id", ondelete="SET NULL"), nullable=True
    )
    #: The product was here before its first take, found by its SKU (m334).
    adopted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    #: What that SKU stood on when it was seen last: its person may rename it or take it away (m334).
    sku_options: Mapped[list | None] = mapped_column(JSON, nullable=True)
    #: Each variant's list as it was said last (m341): ``{set_key, or "": {file: [said, left]}}``, in the list's order.
    #: ``said`` – the number of the take or the press that said last how the file is printed, ``left`` – of the one it
    #: left the list with, 0 – it is there. What has left keeps its count in the product, and only this says that it
    #: left; a 3MF read late does not talk over what was said after it.
    lists: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class DrukArmyVariant(Base):
    __tablename__ = "drukarmy_variants"
    __table_args__ = (
        UniqueConstraint("da_product_id", "set_key", name="uq_drukarmy_variants_set"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    da_product_id: Mapped[int] = mapped_column(ForeignKey("drukarmy_products.id", ondelete="CASCADE"), nullable=False)
    #: Its set of values, in any order (``drukarmy_reading.set_key``).
    set_key: Mapped[str] = mapped_column(String(64), nullable=False)
    options: Mapped[list | None] = mapped_column(JSON, nullable=True)
    option_id: Mapped[int | None] = mapped_column(
        ForeignKey("product_variant_options.id", ondelete="SET NULL"), nullable=True
    )
    #: The option was its person's: what they made of it is not brought up to date (m334).
    adopted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")


class DrukArmyProductFile(Base):
    """One file of a DrukArmy product. It gives no number for it: a file is known by when it was made."""

    __tablename__ = "drukarmy_files"
    __table_args__ = (
        UniqueConstraint("da_product_id", "da_created_at", "da_name", name="uq_drukarmy_files_made"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    da_product_id: Mapped[int] = mapped_column(ForeignKey("drukarmy_products.id", ondelete="CASCADE"), nullable=False)
    da_created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    da_name: Mapped[str] = mapped_column(String(255), nullable=False)
    #: What it is called in the library, the same in everybody's copy.
    library_name: Mapped[str] = mapped_column(String(255), nullable=False)
    part_id: Mapped[int | None] = mapped_column(
        ForeignKey("product_parts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: A model; anything else (an archive, a PDF) lies beside the models and is no part.
    printable: Mapped[bool] = mapped_column(Boolean, nullable=False)
    #: How many a unit takes, as DrukArmy last said: ``{set_key, or "" for a request without a variant: count}``.
    counts: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    #: The print parameters as DrukArmy last said them.
    params: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    #: What stands on the plates of a ready 3MF, by version: ``{"<version>": [[key, name, copies], …]}``. An empty
    #: list – it was read and does not say (m341).
    contents: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    #: DrukArmy took it off. The copies stay, only marked (m341).
    withdrawn: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")


class DrukArmyFilePart(Base):
    """An object of a ready 3MF and the part it is (m341). A file that is one part says so itself."""

    __tablename__ = "drukarmy_file_parts"
    __table_args__ = (
        UniqueConstraint("file_id", "key", name="uq_drukarmy_file_parts_key"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("drukarmy_files.id", ondelete="CASCADE"), nullable=False)
    #: The object by the name a print counts it by (``part_names.name_key``).
    key: Mapped[str] = mapped_column(String(512), nullable=False)
    part_id: Mapped[int | None] = mapped_column(
        ForeignKey("product_parts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: How many a unit takes, as ``DrukArmyProductFile.counts``.
    counts: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class DrukArmyFileCopy(Base):
    """One person's copy of a file: DrukArmy's files are never shared between them unasked."""

    __tablename__ = "drukarmy_file_copies"
    __table_args__ = (
        UniqueConstraint("file_id", "user_id", name="uq_drukarmy_file_copies_person"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("drukarmy_files.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    library_file_id: Mapped[int | None] = mapped_column(
        ForeignKey("library_files.id", ondelete="SET NULL"), nullable=True, index=True
    )
    da_updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    #: The newest version DrukArmy was seen to have.
    newest_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    #: ``waiting`` · ``loading`` · ``ready`` · ``failed`` · ``withheld`` (DrukArmy gives no link for it).
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    error: Mapped[str | None] = mapped_column(String(64), nullable=True)


class DrukArmyFolder(Base):
    """The folder of a product, or of its variant, under one root. Known by its number: a person may
    rename or move it."""

    __tablename__ = "drukarmy_folders"
    __table_args__ = (
        Index("ix_drukarmy_folders_place", "root_folder_id", "da_product_id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    root_folder_id: Mapped[int] = mapped_column(ForeignKey("library_folders.id", ondelete="CASCADE"), nullable=False)
    da_product_id: Mapped[int] = mapped_column(ForeignKey("drukarmy_products.id", ondelete="CASCADE"), nullable=False)
    #: NULL – the product's own folder.
    da_variant_id: Mapped[int | None] = mapped_column(
        ForeignKey("drukarmy_variants.id", ondelete="CASCADE"), nullable=True
    )
    folder_id: Mapped[int] = mapped_column(ForeignKey("library_folders.id", ondelete="CASCADE"), nullable=False)


class DrukArmyTake(Base):
    """What a person took from a request, and the order made of it."""

    __tablename__ = "drukarmy_takes"
    __table_args__ = (
        # One press at a time: the intent is written before DrukArmy is asked.
        Index(
            "ux_drukarmy_takes_open",
            "user_id",
            "request_id",
            unique=True,
            sqlite_where=text("da_id IS NULL"),
            postgresql_where=text("da_id IS NULL"),
        ),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    #: The take's number at DrukArmy; NULL – asked for, and the answer not known yet.
    da_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, unique=True)
    request_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    request_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    #: Whose DrukArmy account took it: the person may connect another one since.
    account_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    line_id: Mapped[int | None] = mapped_column(ForeignKey("project_lines.id", ondelete="SET NULL"), nullable=True)
    #: The numbers of the takes this person already had for the request: what is not among them is the new one.
    known_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)
    asked: Mapped[int] = mapped_column(Integer, nullable=False)
    da_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reserved: Mapped[int | None] = mapped_column(Integer, nullable=True)
    printed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shipped: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: In DrukArmy's archive: there a number that is not shipped yet closes the take.
    archived: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: The request's own state: only a "confirmed" one takes a fulfilled take back into work.
    request_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    #: Its way into their archive once its order is closed: ``due`` – owed, ``done`` – sent, ``left`` – not
    #: BamDude's to move. NULL – nothing to close.
    closing: Mapped[str | None] = mapped_column(String(8), nullable=True)
    #: Its reports as last read: ``{"<number>": [accepted, or null – not rated, digest]}``. NULL – a take
    #: older than this column: what was found defective so far is not guessed.
    reports: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    #: The taken number both sides last stood at, less the defects since; NULL – nobody can say any more
    #: which side changed, and a person is asked. ``correction`` is what the order holds beside the taken
    #: number: the defects, which nobody prints again, less what went out before the order.
    agreed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    correction: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The numbers of the reports there when the order was made: their units are not in its quantity, and no note
    #: of it is of them. NULL – none.
    counted: Mapped[list | None] = mapped_column(JSON, nullable=True)
    #: The taken number as it was before its last change: a page of their site opened before it sends it again.
    reserved_before: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: What BamDude sent last and when, until a reading settles it; written before it goes out.
    sent_reserved: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sent_printed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: What its person was told of already: ``{"asks": [ours, theirs], "cancels_on": "2026-12-30"}``.
    told: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    #: Why the last change was not taken here or there: an English sentence of our own.
    trouble: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: When its files were last compared with DrukArmy's.
    files_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    #: What its order was made of (m339): the take stays of that product with its line gone. NULL – no order was
    #: made yet, or it is older and nothing could tell.
    da_product_id: Mapped[int | None] = mapped_column(
        ForeignKey("drukarmy_products.id", ondelete="SET NULL"), nullable=True
    )
    da_variant_id: Mapped[int | None] = mapped_column(
        ForeignKey("drukarmy_variants.id", ondelete="SET NULL"), nullable=True
    )
    #: What a unit was made of when the order was: ``[[drukarmy_files.id, count], …]``.
    files: Mapped[list | None] = mapped_column(JSON, nullable=True)
    #: Which version of each ready 3MF its order is made of, and what became of its parts there (m341):
    #: ``{"<drukarmy_files.id>": {"at": "<version>", "is": …}}`` – ``waits``, ``held``, ``parts``, ``changed``, ``moved``
    #: or ``unread``, as ``DrukArmyOrderFile.parts`` tells them.
    contents: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    #: How the list differs from ``files`` (m341): ``{"now": [[mark, kind, drukarmy_files.id or null], …], "told",
    #: "settled"}``, the last two – the marks (``drukarmy_lists.Change.id``) of the changes its person was told of and
    #: of those they left as they are. NULL – it never did, as far as is known.
    file_changes: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    #: What was last read of its test print (``drukarmy_reading.kept_check``), and ``words_before`` – the curator's
    #: words as they stood while the take was last with them: nothing takes those away there (m343).
    quality: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    #: What the person should know about how the order was made: ``[{"code", …}]``.
    notes: Mapped[list | None] = mapped_column(JSON, nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


#: A report in one of these goes nowhere any more: DrukArmy has it, or its person gave it up.
FINISHED_REPORTS = ("there", "dropped")


class DrukArmyReport(Base):
    """A parcel sent for a take: BamDude's own dispatch note told to DrukArmy, or one made on its site.

    BamDude's is an intent: the row is written in the note's own transaction, sent afterwards, and a lost
    answer is looked for before anything is sent again.
    """

    __tablename__ = "drukarmy_reports"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    take_id: Mapped[int] = mapped_column(
        ForeignKey("drukarmy_takes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: The dispatch note it tells of; NULL – made on DrukArmy's site, and no note here was found to be it.
    issue_id: Mapped[int | None] = mapped_column(
        ForeignKey("stock_issues.id", ondelete="SET NULL"), nullable=True, unique=True
    )
    # --- what is to be said ---
    #: The note's units of the take's product. It never changes afterwards.
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    #: ``np`` · ``datn``, or another of theirs in a report made there.
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    #: The numbers of reports there that a person said are not this one. NULL – made there, without a note here.
    known: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    # --- how it went ---
    #: ``waiting`` · ``asking`` (a person: is it this one?) · ``refused`` · ``there`` · ``dropped``.
    state: Mapped[str] = mapped_column(String(8), nullable=False)
    #: The last sending whose outcome is not known and the waybill it went with: written before it goes out,
    #: and put back when nothing got there.
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sent_waybill: Mapped[str | None] = mapped_column(String(WAYBILL_MAX), nullable=True)
    try_after: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    #: Why it does not go: an English sentence of our own.
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: While ``asking``: the number of the report there that may be this one.
    asks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    #: What its person was told of already.
    told: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # --- the report there, as last read ---
    da_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, unique=True)
    da_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    da_waybill: Mapped[str | None] = mapped_column(String(255), nullable=True)
    da_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Where the parcel is, in DrukArmy's words, and what the recipient made of it.
    parcel: Mapped[str | None] = mapped_column(String(255), nullable=True)
    quality: Mapped[str | None] = mapped_column(String(32), nullable=True)
    accepted: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # --- one waybill in two places ---
    #: The last one both sides had; "" – none on either. NULL – never compared.
    agreed_waybill: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: The old number while it is being taken off DrukArmy's list.
    freeing: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: The note's number that went only as a comment: DrukArmy has it in another report.
    unshared: Mapped[str | None] = mapped_column(String(WAYBILL_MAX), nullable=True)


#: A test print in one of these goes nowhere any more.
FINISHED_SAMPLES = ("there", "ended")


class DrukArmySample(Base):
    """A test print for the take's curator (m343): an intent, like a report. The row is written by the press,
    its files go one by one afterwards, and each is looked for by its name before it goes again."""

    __tablename__ = "drukarmy_samples"
    __table_args__ = (
        # One on its way at a time: a second press finds it.
        Index(
            "ux_drukarmy_samples_one",
            "take_id",
            unique=True,
            sqlite_where=text("state IN ('waiting', 'refused')"),
            postgresql_where=text("state IN ('waiting', 'refused')"),
        ),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    take_id: Mapped[int] = mapped_column(
        ForeignKey("drukarmy_takes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: The order its photos are of: it goes with it.
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    # --- what is said of it ---
    #: How long one kit prints.
    minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Takes the place of what the take has there; "" – empties it.
    comment: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    # --- what stood there at the press: whose answer a refusal is ---
    rejected_then: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    #: The numbers of the files that were there.
    known: Mapped[list | None] = mapped_column(JSON, nullable=True)
    #: The curator's words then.
    words_then: Mapped[str | None] = mapped_column(Text, nullable=True)
    # --- how it goes ---
    #: ``waiting`` · ``refused`` · ``there`` – all of it, or what of it went before its person gave the rest up ·
    #: ``ended`` – the rest is not to go: it was answered, or there is nobody to show it to.
    state: Mapped[str] = mapped_column(String(8), nullable=False)
    #: The time and the comment are written there.
    fields_there: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    #: What an hour without getting there is counted from: the press, or the end of its video's processing.
    since: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    #: The last file whose outcome is not known: written before it goes out, put back when nothing got there.
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    try_after: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    #: Why it does not go: an English sentence of our own.
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: What its person was told of already.
    told: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # --- what the curator said of it ---
    #: ``accepted`` · ``rejected``; NULL – nothing yet.
    verdict: Mapped[str | None] = mapped_column(String(8), nullable=True)
    #: As in ``DrukArmyTake.quality``.
    reasons: Mapped[list | None] = mapped_column(JSON, nullable=True)
    words: Mapped[str | None] = mapped_column(Text, nullable=True)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class DrukArmyPhoto(Base):
    """A photo, or a video (m343), of what was printed for an order. It is the order's; a report or a test print
    takes the ones it goes with, and a video is never a report's."""

    __tablename__ = "drukarmy_photos"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    #: NULL – the order was deleted while the report still waits for its photos.
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: NULL – no parcel yet.
    report_id: Mapped[int | None] = mapped_column(
        ForeignKey("drukarmy_reports.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: The test print it belongs to (m343); never beside a report.
    sample_id: Mapped[int | None] = mapped_column(
        ForeignKey("drukarmy_samples.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: DrukArmy has it, as a file of its test print.
    arrived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    #: ``processing`` · ``ready`` · ``failed``; NULL – a photo. A video has no file here before it is ready.
    video: Mapped[str | None] = mapped_column(String(10), nullable=True)
    seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Why the video was not made: an English sentence of our own.
    failure: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: The file's name in ``DATA_DIR/drukarmy-photos``; the small copy is named after it.
    stored_name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    #: As it was on the device it came from. Shown, never used as a path.
    original_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    uploaded_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
