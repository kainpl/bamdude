"""Library models for file manager functionality."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Select,
    String,
    Text,
    and_,
    false,
    func,
    or_,
    select,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.core.database import Base


class LibraryFolder(Base):
    """Folder for organizing library files."""

    __tablename__ = "library_folders"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("library_folders.id", ondelete="CASCADE"), nullable=True)

    # External folder flags (for folders that point to external paths)
    is_external: Mapped[bool] = mapped_column(Boolean, default=False)
    external_readonly: Mapped[bool] = mapped_column(Boolean, default=False)
    external_show_hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    external_path: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # DORMANT (2026-08-29) — the folder-to-archive link was removed; no route
    # reads or writes this column any more (archives are print history, not a
    # filing destination). Left in place because migrations are frozen —
    # dropping the column + its unique index is a future migration. Product
    # links live in the ``product_folders`` pivot — see ``products``
    # below — and are unaffected.
    #
    # ⚠️ **One archive belonged to at most one folder** — the unique index in
    # ``__table_args__`` (and m133 for existing installs). It was a plain FK, so
    # several folders could claim one archive while the archive page only ever
    # drew the first it found: the second binding existed in the database and
    # nowhere on screen. NULLs are exempt from a unique index on both back ends,
    # which is what makes "unlinked" the ordinary case it should be.
    archive_id: Mapped[int | None] = mapped_column(ForeignKey("print_archives.id", ondelete="SET NULL"), nullable=True)

    __table_args__ = (Index("ix_library_folders_archive_id_unique", "archive_id", unique=True),)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    # Real on-disk mtime for external (mapped/NAS) folders, refreshed on every
    # scan. Nullable on purpose: internal folders have no disk directory of
    # their own, and external rows scanned before this column existed backfill
    # on the next scan. Readers must COALESCE onto ``updated_at`` so both cases
    # still contribute a sort key (#2680).
    fs_modified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Ownership (N56, upstream 6735e4556, m268): who made the folder, and whether it is
    # shared with everyone. A ``library:read_own`` user sees their own folders, shared
    # ones and the folders holding their files (``services/library_folder_access``). A
    # folder made without an actor (scanner, system folders) is created shared.
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    shared: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

    # Relationships
    parent: Mapped["LibraryFolder | None"] = relationship(
        "LibraryFolder",
        back_populates="children",
        remote_side="LibraryFolder.id",
        foreign_keys="LibraryFolder.parent_id",
    )
    children: Mapped[list["LibraryFolder"]] = relationship(
        "LibraryFolder",
        back_populates="parent",
        foreign_keys="LibraryFolder.parent_id",
        cascade="all, delete-orphan",
    )
    files: Mapped[list["LibraryFile"]] = relationship(
        back_populates="folder",
        passive_deletes="all",
    )
    # Products this folder belongs to (spec 2026-09-02: files link to products, not projects).
    products: Mapped[list["Product"]] = relationship(
        "Product",
        secondary="product_folders",
        back_populates="library_folders",
    )
    archive: Mapped["PrintArchive | None"] = relationship()


class LibraryFile(Base):
    """File stored in the library."""

    __tablename__ = "library_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    # The row's own identity (m253), written once by this default when the row is inserted and never again.
    # SQLite hands a deleted row's id (and, in the same second, its created_at) to the next row, so neither
    # proves that a stored reference still names the same row; this does. A rename, a move on a share and a
    # re-slice keep the row and so the identity; a file deleted and registered again is a new row.
    recovery_identity: Mapped[str | None] = mapped_column(
        String(36), default=lambda: str(uuid4()), unique=True, index=True
    )
    folder_id: Mapped[int | None] = mapped_column(ForeignKey("library_folders.id", ondelete="CASCADE"), nullable=True)
    # Product links live in the ``product_files`` pivot — see the
    # ``products`` relationship below. A file is attached to a product,
    # never to an order (spec 2026-09-02).

    # External file flag
    is_external: Mapped[bool] = mapped_column(Boolean, default=False)

    # File info
    filename: Mapped[str] = mapped_column(String(255))  # Original filename
    file_path: Mapped[str] = mapped_column(String(500))  # Storage path
    # Primary format identity — singular value: "3mf"/"gcode"/"stl"/"step"/
    # "stp"/"unknown". Sliced 3MFs (container ".gcode.3mf") collapse to
    # "gcode" so the file-manager surfaces them under the same affordances
    # as raw .gcode files. Composite identity (e.g. "sliced 3MF carries
    # both gcode and 3mf badges") lives in ``file_tags`` below — this
    # column stays single-string so legacy filters / FTS / Telegram
    # listings keep working unchanged.
    file_type: Mapped[str] = mapped_column(String(10))
    # Composite tag array driving frontend badges + chip-row multi-select
    # filter. Computed by :func:`services.library_helpers.compute_file_tags`
    # at every write site; the m036 migration backfills existing rows from
    # ``file_type`` + ``file_metadata`` + ``source_type`` + ``swap_compatible``.
    # Tags currently emitted: format (3mf/gcode/stl/step), structure
    # (multiplate/swap), provenance (sliced/makerworld/project).
    file_tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list, server_default="[]")
    file_size: Mapped[int] = mapped_column(Integer)
    file_hash: Mapped[str | None] = mapped_column(String(64))  # SHA256 for duplicate detection
    thumbnail_path: Mapped[str | None] = mapped_column(String(500))
    # A STEP file's view mesh (m279): the converter's own mesh of the thumbnail attempt, a binary STL beside the
    # PNG in the library's thumbnails dir. Written ONLY by library_preview.attach_result, in the picture's CAS;
    # valid only by services/library_view_mesh.view_mesh_state (identity = "<file_hash>|<VIEW_MESH_RECIPE>").
    view_mesh_path: Mapped[str | None] = mapped_column(String(500))
    view_mesh_identity: Mapped[str | None] = mapped_column(String(100))

    # Extracted metadata (from 3MF parser)
    file_metadata: Mapped[dict | None] = mapped_column(JSON)

    # Usage tracking. Increment on successful queue completion only
    # (failed/cancelled don't count) so the field reflects successful
    # usage rather than attempt count (#1008).
    print_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_printed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # ⚠️ LEGACY, unused: Bambuddy's single notes text. m231 moved whatever it held
    # into the notes thread (``library_file_notes`` / ``file_notes`` below) and the
    # API no longer reads or writes it. The column stays only because dropping it
    # would mean recreating the table; never read it, never offer it again.
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Provenance — populated by MakerWorld import + slicer output (m033). NULL
    # for plain uploads. ``source_url`` is indexed because MakerWorld dedup
    # queries by canonical URL on every import.
    source_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True, index=True)
    # The operator's own link (m232) — a Printables page, a datasheet. Written by
    # hand through ``PUT /library/files/{id}/external-url`` (http/https only),
    # never fetched by the server; apart from the provenance above.
    external_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)

    # User tracking (Issue #206)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    # Swap mode compatibility (processed for plate swapper)
    swap_compatible: Mapped[bool] = mapped_column(Boolean, default=False)
    # The hash-bound carrier of the declaration above (swap-source-declaration spec r3 §3, §8): who declared it
    # and for which bytes. Read and written only by services/swap_compatibility, with the bool beside it.
    swap_source_declaration: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Whether per-object skipping will work for this file — ``gcode_label_objects``
    # AND ``exclude_object``, both from ``Metadata/project_settings.config``.
    # Denormalised out of ``file_metadata`` (m114) so the file list can badge it
    # without a JSON dig per row, and so it stays filterable server-side. Always
    # written through ``services.library_helpers.skip_objects_supported_from_metadata``
    # — never inline — so the badge cannot disagree with the live 3MF gate the
    # preview reads.
    skip_objects_supported: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    # Real on-disk mtime, recorded by the external scan and refreshed on every
    # re-scan. This is the whole point of #2680: a bulk external scan stamps the
    # *same* ``updated_at`` on every row it touches, so sorting by it ties across
    # the whole batch and orders arbitrarily — nothing captured when the file was
    # actually written. Nullable so internal uploads and pre-column rows keep
    # working; readers COALESCE onto ``updated_at``.
    fs_modified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Soft-delete / trash bin (#1008). When non-null, the file is in the
    # trash and should not appear in normal listings. A background sweeper
    # hard-deletes rows whose deleted_at is older than the retention window.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)

    @classmethod
    def active(cls) -> "Select[tuple[LibraryFile]]":
        """Select statement that excludes trashed (soft-deleted) files.

        Use this as the starting point for any user-facing library listing
        or lookup so trashed files don't leak into normal flows. Endpoints
        that specifically operate on trashed rows (trash list, restore,
        sweeper) build their own query with ``deleted_at.isnot(None)``.
        """
        return select(cls).where(cls.deleted_at.is_(None))

    @classmethod
    def is_printable(cls):
        """SQL predicate for "this file can be sent to a printer as-is".

        The SQL twin of the frontend's ``isSliced`` (``file_tags`` contains
        ``gcode``). Expressed against the columns the tag is computed FROM,
        because ``file_tags`` is a JSON array and portable containment across
        SQLite and PostgreSQL is not worth the cast gymnastics — while
        ``file_type`` plus the content flag are both plain lookups.

        ⚠️ ``file_type`` alone is NOT the answer, and getting that wrong is
        exactly the bug this exists to close: ``detect_file_type`` collapses
        ``.gcode.3mf`` to ``"gcode"`` and leaves ``"3mf"`` for **unsliced**
        packages, so the Telegram bot's "printable" list selected
        ``file_type == "3mf"`` and thereby showed only the files that cannot be
        printed — 29 of them, while hiding the 103 that can.

        ⚠️ A missing flag counts as printable for a ``gcode`` row. Rows written
        before the content check exists have no answer, and the filename rule
        is what they were created under; treating unknown as "not printable"
        would empty the list on any install that has not run the m137 backfill.
        """
        sliced = cls.file_metadata["has_sliced_gcode"].as_boolean()
        return or_(
            and_(cls.file_type == "gcode", or_(sliced.is_(None), sliced.is_(True))),
            and_(cls.file_type == "3mf", sliced.is_(True)),
        )

    # Relationships
    folder: Mapped["LibraryFolder | None"] = relationship(back_populates="files")
    # Products this file belongs to (spec 2026-09-02: files link to products, not projects).
    products: Mapped[list["Product"]] = relationship(
        "Product",
        secondary="product_files",
        back_populates="library_files",
    )
    created_by: Mapped["User | None"] = relationship()
    # #1268 — user-authored cross-cutting tags (M2M). DISTINCT from the
    # ``file_tags`` JSON column above (m036 system-computed badges): this
    # relationship is the user-editable label catalog. Never conflate them.
    tags: Mapped[list["LibraryTag"]] = relationship(
        secondary="library_file_tags",
        back_populates="files",
    )
    # gh#3 - delete notes alongside the file at the ORM level; the DB FK also
    # has ON DELETE CASCADE for direct SQL deletes, but ORM cascade covers
    # in-session `db.delete(file)` calls regardless of SQLite pragma state.
    file_notes: Mapped[list["LibraryFileNote"]] = relationship(
        "LibraryFileNote",
        cascade="all, delete-orphan",
        # passive_deletes=False → ORM explicitly deletes children before the
        # parent, which works regardless of SQLite `PRAGMA foreign_keys` state.
        # PostgreSQL FKs handle it at the DB level too; both paths converge.
        passive_deletes=False,
    )
    # m056 — 1:1 MakerWorld source metadata. Same cascade rationale as
    # ``file_notes``: ORM-side deletion covers in-session deletes
    # regardless of SQLite FK pragma state; the DB FK also has CASCADE.
    makerworld_meta: Mapped["LibraryFileMakerworldMeta | None"] = relationship(
        "LibraryFileMakerworldMeta",
        back_populates="library_file",
        cascade="all, delete-orphan",
        passive_deletes=False,
        uselist=False,
    )


def owner_scope_sees(row, user_id: int | None) -> bool:
    """May a caller WITHOUT ``library:read_all`` see this file? THE ownership rule
    of library reads — ``routes/library._library_file_visible`` and every other
    reader ask it; the trash and the caller's right to read at all are theirs.

    The caller's own file — and a file nobody owns that lives in an EXTERNAL
    folder: the scanner files what it finds on a share without an owner, and a
    mounted share is shared (owner, 2026-11-16). An ownerless file in managed
    storage still needs ``read_all``. ``row`` may be a narrow result row: one
    without ``is_external`` stays hidden.
    """
    owner = getattr(row, "created_by_id", None)
    if owner is None:
        return bool(getattr(row, "is_external", False))
    return user_id is not None and owner == user_id


def owner_scope_clause(user_id: int | None):
    """The SQL twin of :func:`owner_scope_sees`, over ``LibraryFile``."""
    shared = and_(LibraryFile.created_by_id.is_(None), LibraryFile.is_external.is_(True))
    if user_id is None:
        return shared
    return or_(LibraryFile.created_by_id == user_id, shared)


class LibraryTag(Base):
    """User-authored cross-cutting label for library files (#1268). name_key =
    LOWER(TRIM(name)) so case/space variants collide on the UNIQUE index → 409.
    NOT the same as LibraryFile.file_tags (computed system badges, m036)."""

    __tablename__ = "library_tags"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    # Uniqueness is COMPOSITE with ``is_system`` — see __table_args__. A plain
    # unique name_key would let a pre-existing user tag named after a system one
    # block the m128 seed, leaving only bad options: rename somebody's data, or
    # prefix every system row forever.
    name_key: Mapped[str] = mapped_column(String(64), nullable=False)
    # System tags are handed out by the system: computed from the file, never
    # editable, never detachable. ``code`` is the stable identifier
    # (``3mf``, ``sliced``, …) that ``compute_file_tags`` emits; NULL on user
    # tags. The DISPLAY name stays in i18n — storing the rendered string here
    # would make system tags untranslatable — so ``name`` holds the English
    # label as a fallback for non-UI consumers (API clients, the Telegram bot).
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())
    files: Mapped[list["LibraryFile"]] = relationship(secondary="library_file_tags", back_populates="tags")

    __table_args__ = (
        # Indexes rather than UniqueConstraints: an index can be added to an
        # existing SQLite table with plain DDL, a table constraint cannot.
        Index("ix_library_tags_name_key_is_system", "name_key", "is_system", unique=True),
        # Nullable is fine — SQLite and PostgreSQL both treat NULLs as distinct
        # in a unique index, so every user tag carries NULL while no two system
        # rows can share a code.
        Index("ix_library_tags_code", "code", unique=True),
    )


class LibraryFileTag(Base):
    """Association between library files and user tags (#1268). Composite PK
    prevents dup (file,tag); both FKs ON DELETE CASCADE."""

    __tablename__ = "library_file_tags"

    file_id: Mapped[int] = mapped_column(ForeignKey("library_files.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("library_tags.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


from backend.app.models.archive import PrintArchive  # noqa: E402, F811
from backend.app.models.library_file_makerworld_meta import LibraryFileMakerworldMeta  # noqa: E402, F401
from backend.app.models.library_file_note import LibraryFileNote  # noqa: E402, F401
from backend.app.models.product import Product  # noqa: E402, F401
from backend.app.models.user import User  # noqa: E402, F811

# Migration-owned indexes must survive portable DDL as well.
Index("ix_library_file_tags_tag_id", LibraryFileTag.tag_id)
Index(
    "ix_library_files_file_hash_active",
    LibraryFile.file_hash,
    sqlite_where=text("deleted_at IS NULL"),
    postgresql_where=text("deleted_at IS NULL"),
)
