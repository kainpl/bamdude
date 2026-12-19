"""CSV import/export for the spool inventory (#1576).

One module owns the round-trip: the same fixed column schema is used to
serialise existing spools out and to parse + validate a user-supplied CSV
back in. Validation reuses the `SpoolCreate` Pydantic model so the CSV path
and the form path share a single source of truth — anything the form rejects,
the import rejects too, with the same rules.

The import flow is two-phase by design: `parse_and_validate()` never writes.
The route calls it once for the dry-run preview (so the user sees per-row
valid/error/skipped before committing) and again on confirm, then persists
only the rows that came back `valid`.
"""

import csv
import io
import re
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import Float, Integer, Numeric, func, inspect as sa_inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core import pg_sequences
from backend.app.models.color_catalog import ColorCatalogEntry
from backend.app.models.spool import Spool
from backend.app.schemas.spool import SpoolCreate, naive_utc
from backend.app.services import table_export
from backend.app.utils.spreadsheet import needs_csv_text_prefix
from backend.app.utils.tag_normalization import is_bambu_tray_uuid, normalize_tag_uid, normalize_tray_uuid

# Fixed CSV header, in output order. Round-trips cleanly: export writes these
# columns, import expects them. `material` is the only required field; the rest
# are optional. Keep aligned with the SpoolCreate fields referenced below.
#
# `remaining` is a derived, export-only column (= label_weight - weight_used).
# It's written out for human readability and round-trip clarity, but ignored on
# import — `weight_used` is the source of truth, and accepting both would let
# them contradict. `last_used` is a timestamp the model carries but SpoolCreate
# does not, so import applies it to the ORM object directly (see persist path);
# `last_dried_at` travels the same way.
# `storage_location`, `category` and `low_stock_threshold_pct` are SpoolCreate
# fields included so a round-trip preserves them (they'd otherwise be lost).
# New exports list the text fields actually prefixed on each row. A literal
# apostrophe in any other field then survives re-import, even before a formula.
#
# `id` and `label_identity` (C32, upstream #3520) carry a spool from one install
# to another: a printed label's QR code names the spool by its number and by a key
# made from the number and the row's label identity (`spool_label_identity`), so
# both have to arrive for the label to find its spool. Import keeps them only for
# a number this install never handed out (`decide_numbers`); an empty `id` is a new
# spool.
_TEXT_ESCAPES_COLUMN = "__bamdude_text_escapes_v1"
_LEGACY_TEXT_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

CSV_COLUMNS = [
    "id",
    "material",
    "brand",
    "subtype",
    "color_name",
    "rgba",
    "extra_colors",
    "effect_type",
    "label_weight",
    "weight_used",
    "remaining",
    "cost_per_kg",
    "nozzle_temp_min",
    "nozzle_temp_max",
    "last_used",
    "last_dried_at",
    "note",
    "storage_location",
    "category",
    "low_stock_threshold_pct",
    "material_number",
    "purchase_location",
    "label_identity",
    # Tag and preset fields (N28, upstream #3324): the RFID tag a spool is linked to, the
    # empty-spool weight and the slicer preset. Imported, so a spool that comes back in from a
    # file (a BambuMan export, or a copy of this inventory) stays linked to its tag instead of
    # turning up as a second, unlinked copy.
    "tag_uid",
    "tray_uuid",
    "slicer_filament",
    "slicer_filament_name",
    "core_weight",
    "data_origin",
    "tag_type",
    # Whether the used weight is locked against the AMS remain% sync. A file without this
    # column (or with the cell empty) locks an imported used weight, as the other create paths
    # do; a stated value is kept.
    "weight_locked",
]

# Columns of the spool table the export leaves out: `archived_at` is always empty, the
# export covers active spools only.
_EXPORT_SKIP = {"archived_at"}


def export_columns() -> list[str]:
    """Every column the export writes: the importable ones, then the rest (N28, upstream #3324).

    CSV_COLUMNS lead in their fixed order, so a file stays readable by anything that
    expects that layout. After them come all the other columns of the spool table in model
    order, read from the model itself: a column added to Spool later is exported without
    touching this module. The extra columns are export-only -- the importer recognises them
    and leaves them out.
    """
    extra = [
        attr.key
        for attr in sa_inspect(Spool).column_attrs
        if attr.key not in CSV_COLUMNS and attr.key not in _EXPORT_SKIP
    ]
    return CSV_COLUMNS + extra


# Upload ceiling for the import endpoint. A spool inventory CSV is a few KB
# even with thousands of rows; 5 MB is a generous cap that still refuses an
# OOM-sized body before it's read into memory.
MAX_CSV_IMPORT_BYTES = 5 * 1024 * 1024

# How high a number a file may keep (C32). The counter only ever goes up, so a kept number near
# the top of the id column's range would leave no number for the next spool, for good: a number
# past the column's range (INTEGER on PostgreSQL) is a row error, and one far above this install's
# own numbers is given a new one instead.
_MAX_SPOOL_NUMBER = 2**31 - 1
_MAX_NUMBER_JUMP = 1_000_000

# Columns whose CSV cell must be coerced to a number before SpoolCreate sees it.
# DictReader hands us strings; SpoolCreate wants int/float. Empty cell → omit
# the field (falls back to the schema default / None).
_TAG_TEXT_COLUMNS = ("tag_uid", "tray_uuid", "slicer_filament", "slicer_filament_name", "data_origin", "tag_type")
_TAG_ID_COLUMNS = ("tag_uid", "tray_uuid")
_INT_COLUMNS = {"label_weight", "core_weight", "nozzle_temp_min", "nozzle_temp_max", "low_stock_threshold_pct"}
_FLOAT_COLUMNS = {"cost_per_kg", "weight_used"}

# Cell values a boolean column accepts, case-insensitive. The export writes str(bool).
_BOOL_VALUES = {"true": True, "1": True, "yes": True, "false": False, "0": False, "no": False}

# label_weight default, pulled from the schema so the weight_used bounds check
# stays in sync if the schema default ever changes.
_DEFAULT_LABEL_WEIGHT = SpoolCreate.model_fields["label_weight"].default


class ImportRowResult(BaseModel):
    """Per-row outcome of a parse+validate pass.

    `spool` carries the validated, SpoolCreate-shaped dict for `valid` rows so
    the route can persist without re-parsing. `resolved_color` flags rows whose
    rgba/extra_colors/effect_type were filled in from the Color Catalog rather
    than supplied in the CSV — surfaced in the preview so the user knows a
    colour was inferred.
    """

    row_number: int  # 1-based data row (header is not counted)
    status: str  # "valid" | "error" | "skipped"
    # The number the spool is created with (C32, upstream #3520); None takes the next free one.
    keeps_id: int | None = None
    # What the file asked for, kept apart from the decision so an import can decide again under
    # the write lock (``decide_numbers``). Not sent: the label identity is the label key's secret
    # half, and the answer only needs the number.
    requested_id: int | None = Field(default=None, exclude=True)
    requested_label_identity: str | None = Field(default=None, exclude=True)
    keeps_label_identity: str | None = Field(default=None, exclude=True)
    reason: str | None = None
    material: str | None = None
    brand: str | None = None
    color_name: str | None = None
    rgba: str | None = None
    resolved_color: bool = False
    # True when the colour was resolved from a catalog entry of a DIFFERENT
    # material (no exact material match existed). Surfaced so the preview can
    # warn the user the colour came from another material's variant.
    cross_material_color: bool = False
    # True when an active spool with the same material+brand+color_name already
    # exists. Informational only — the import still creates the row (there's no
    # unique constraint); the preview warns so a double-click / re-upload of the
    # same CSV doesn't silently duplicate the inventory.
    duplicate_of_existing: bool = False
    spool: dict | None = None


class ImportPreview(BaseModel):
    """Result of a dry-run (or the pre-write pass of a real import)."""

    columns: list[str]
    total: int
    valid_count: int
    error_count: int
    skipped_count: int
    rows: list[ImportRowResult]
    warnings: list[str] = []


class ImportResult(BaseModel):
    """Summary returned after a real (non-dry-run) import."""

    created: int
    skipped: int
    errors: int
    error_rows: list[ImportRowResult] = []


# What a locale-bound spreadsheet actually varies: the cell delimiter, the
# decimal mark, and (rarely) a legacy encoding. Import defaults every knob to
# 'auto' — sniffed delimiter, strict decimal-comma tolerance, UTF-8 — and the
# explicit choices exist for what auto cannot safely guess: cp1251/cp1252
# decode almost ANY byte string, so they are never guessed, only chosen; a
# thousands-separated number is only unambiguous once the user names the
# decimal mark.
_DELIMITER_BY_NAME = {"comma": ",", "semicolon": ";", "tab": "\t"}
_IMPORT_CODECS = {"utf-8": "utf-8-sig", "windows-1251": "cp1251", "windows-1252": "cp1252"}
# Columns the export rewrites dot→comma when asked for a comma decimal.
_EXPORT_NUMERIC_COLUMNS = {
    "label_weight",
    "weight_used",
    "remaining",
    "cost_per_kg",
    "nozzle_temp_min",
    "nozzle_temp_max",
    "low_stock_threshold_pct",
}


def _export_numeric_columns() -> set[str]:
    """The export's number columns: rewritten dot -> comma on request, never text-prefixed.

    The fixed ones above, and every number column of the spool table, so an export-only
    column added later is written as a number too.
    """
    numeric = set(_EXPORT_NUMERIC_COLUMNS)
    for attr in sa_inspect(Spool).column_attrs:
        if any(isinstance(column.type, (Integer, Float, Numeric)) for column in attr.columns):
            numeric.add(attr.key)
    return numeric


def _sniff_delimiter(text: str) -> str:
    """The delimiter is whichever candidate splits the header widest.

    Our own export writes commas, but a spreadsheet in a European locale
    re-saves CSV with ';' (LibreOffice/Excel list separator — measured live
    2026-08-25: an exported inventory edited in Calc came back
    semicolon-separated and the whole header read as one unknown column),
    and a tab-separated paste is real too. Counted on the header line only —
    data cells may legitimately contain commas.
    """
    header_line = text.split("\n", 1)[0]
    counts = {d: header_line.count(d) for d in (",", ";", "\t")}
    best = max(counts, key=lambda d: counts[d])
    return best if counts[best] > 0 else ","


_DECIMAL_COMMA_RE = re.compile(r"^-?\d+,\d+$")


def _numeric_text(value: str, decimal: str = "auto") -> str:
    """Normalise a numeric cell for ``float()`` under the chosen decimal mark.

    ``auto`` accepts the strict decimal-comma form ('1027,5' — one comma,
    digits both sides) and nothing else, so a thousands-separated '1.027,5'
    fails loudly instead of importing a wrong number. An EXPLICIT mark also
    strips the other character as a thousands separator — that rewrite is
    only unambiguous once the user has named the decimal.
    """
    if decimal == "comma":
        return value.replace(".", "").replace(",", ".")
    if decimal == "dot":
        return value.replace(",", "")
    return value.replace(",", ".", 1) if _DECIMAL_COMMA_RE.match(value) else value


def _normalize_header(name: str) -> str:
    """Map a CSV header cell to a canonical field name.

    Case- and space-tolerant: "Color Name", "color-name", " COLOR_NAME "
    all collapse to "color_name".
    """
    return name.strip().lower().replace(" ", "_").replace("-", "_")


def _normalize_rgba(value: str) -> str | None:
    """Coerce a user-supplied colour cell to 8-char RRGGBBAA hex, or None.

    Accepts an optional leading `#` and a 6-char RRGGBB form (alpha defaults to
    `ff`). Returns None if the value isn't valid hex of length 6 or 8 — the
    caller turns that into a row error so it isn't silently dropped.
    """
    raw = value.strip().lstrip("#")
    if len(raw) not in (6, 8):
        return None
    try:
        int(raw, 16)
    except ValueError:
        return None
    if len(raw) == 6:
        raw += "ff"
    return raw.lower()


def _parse_datetime(value: str) -> datetime | None:
    """Parse an ISO-8601 timestamp as naive UTC, or None if it isn't valid.

    Accepts what `datetime.isoformat()` produces (what export writes) plus a
    trailing 'Z' for UTC, which `fromisoformat` rejects before Python 3.11.
    """
    raw = value.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    except (ValueError, OverflowError):
        return None


async def _load_color_catalog(db: AsyncSession) -> list[ColorCatalogEntry]:
    """Load the whole Color Catalog once so per-row resolution is in-memory.

    A CSV can hold hundreds of rows; resolving each with its own SELECT would
    be an N+1 against a small, rarely-changing table. We pull it once here and
    let `_resolve_color` match against the list.
    """
    result = await db.execute(select(ColorCatalogEntry))
    return list(result.scalars().all())


def _spool_key(material: str | None, brand: str | None, color_name: str | None) -> tuple[str, str, str]:
    """Case/space-insensitive identity used for the duplicate soft-warn."""
    return (
        (material or "").strip().lower(),
        (brand or "").strip().lower(),
        (color_name or "").strip().lower(),
    )


async def _load_existing_spool_keys(db: AsyncSession) -> set[tuple[str, str, str]]:
    """Load material+brand+color_name keys of active spools for the dup warning.

    Spool has no unique constraint, so a double-click or re-upload of the same
    CSV would silently duplicate the inventory. We pull the active spools' keys
    once and let the preview flag matching rows — informational only, the import
    still creates them.
    """
    result = await db.execute(select(Spool.material, Spool.brand, Spool.color_name).where(Spool.archived_at.is_(None)))
    return {_spool_key(m, b, c) for m, b, c in result.all()}


def _tag_identity(field: str, value: str | None) -> str | None:
    """A tag id as the AMS lookup and link-tag store it, or None when it names nothing.

    Hex digits only, upper case (``normalize_tag_uid`` / ``normalize_tray_uuid``): a lower-case
    id or one written with colons (04:a3:...) would never match the printer's exact compare. A
    value that normalises to empty, or to all zeros (a tag without an id), identifies nothing.
    """
    normalize = normalize_tag_uid if field == "tag_uid" else normalize_tray_uuid
    key = normalize(value)
    return key if key.strip("0") else None


async def _load_linked_tags(db: AsyncSession) -> dict[tuple[str, str], int]:
    """``(field, tag id)`` -> the active spool it is linked to, lowest number first.

    Normalised like the import's values, so a tag stored as an older import wrote it still
    matches.
    """
    result = await db.execute(
        select(Spool.id, Spool.tag_uid, Spool.tray_uuid).where(Spool.archived_at.is_(None)).order_by(Spool.id)
    )
    linked: dict[tuple[str, str], int] = {}
    for spool_id, tag_uid, tray_uuid in result.all():
        for field, value in zip(_TAG_ID_COLUMNS, (tag_uid, tray_uuid), strict=True):
            key = _tag_identity(field, value)
            if key:
                linked.setdefault((field, key), spool_id)
    return linked


def _row_tag_conflict(data: dict, linked: dict[tuple[str, str], int]) -> str | None:
    """The row's error when a tag it carries is already linked to an active spool."""
    for field in _TAG_ID_COLUMNS:
        key = data.get(field)
        if key and (field, key) in linked:
            return f"{field} {key} is already linked to spool #{linked[(field, key)]}"
    return None


def _resolve_color(
    catalog: list[ColorCatalogEntry], brand: str | None, color_name: str | None, material: str | None
) -> tuple[str, str | None, str | None, bool] | None:
    """Match brand + color_name against the preloaded catalog (case-insensitive).

    Returns (rgba, extra_colors, effect_type, cross_material) on a match, else
    None. Prefers an entry whose material matches the row; a catalog entry with
    a NULL material is the project's "matches any material" convention and counts
    as an exact match too. Only when neither exists does it fall back to another
    material's entry and set cross_material=True so the caller can warn that the
    colour came from a different material's variant.
    """
    if not brand or not color_name:
        return None

    brand_l = brand.strip().lower()
    name_l = color_name.strip().lower()
    material_l = material.strip().lower() if material else None

    matches = [
        entry
        for entry in catalog
        if entry.hex_color and entry.manufacturer.lower() == brand_l and entry.color_name.lower() == name_l
    ]
    if not matches:
        return None

    exact = next(
        (e for e in matches if e.material is None or (material_l and e.material.lower() == material_l)),
        None,
    )
    row = exact or matches[0]
    cross_material = exact is None

    rgba = _normalize_rgba(row.hex_color)
    if rgba is None:
        return None
    return rgba, row.extra_colors, row.effect_type, cross_material


def _readable_validation_error(exc: ValidationError) -> str:
    """Flatten a Pydantic ValidationError into one short, user-facing line."""
    parts = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", ())) or "value"
        parts.append(f"{loc}: {err.get('msg', 'invalid')}")
    return "; ".join(parts)


def _empty_preview(warnings: list[str]) -> ImportPreview:
    """A preview with no rows — used for the early-exit cases (bad/empty file)."""
    return ImportPreview(
        columns=CSV_COLUMNS,
        total=0,
        valid_count=0,
        error_count=0,
        skipped_count=0,
        rows=[],
        warnings=warnings,
    )


async def parse_and_validate(
    raw_bytes: bytes,
    db: AsyncSession,
    *,
    encoding: str = "auto",
    delimiter: str = "auto",
    decimal: str = "auto",
) -> ImportPreview:
    """Parse a CSV blob, validate + colour-resolve each row. Never writes.

    Decodes per ``encoding`` ('auto' = UTF-8, BOM tolerant), reads against the
    fixed schema with the chosen (or sniffed) ``delimiter``, and classifies
    each row as valid / error / skipped. Valid rows carry a SpoolCreate-shaped
    `spool` dict ready to persist.
    """
    warnings: list[str] = []

    try:
        text = raw_bytes.decode(_IMPORT_CODECS.get(encoding, "utf-8-sig"))
    except UnicodeDecodeError:
        return _empty_preview(
            [
                "File is not valid UTF-8 text. If a spreadsheet saved it in a legacy "
                "encoding, pick that encoding in the import options."
                if encoding == "auto"
                else f"File could not be decoded as {encoding}."
            ]
        )

    reader = csv.reader(io.StringIO(text), delimiter=_DELIMITER_BY_NAME.get(delimiter) or _sniff_delimiter(text))
    try:
        header = next(reader)
    except StopIteration:
        return _empty_preview(["CSV is empty."])

    norm_header = [_normalize_header(h) for h in header]
    known = set(CSV_COLUMNS)
    escape_index = norm_header.index(_TEXT_ESCAPES_COLUMN) if _TEXT_ESCAPES_COLUMN in norm_header else None
    # Columns only the export writes (every other spool field) are recognised, so a file
    # exported from here is not reported as having unknown columns.
    export_only = set(export_columns()) - known
    unknown = [h for h in norm_header if h and h not in known and h not in export_only and h != _TEXT_ESCAPES_COLUMN]
    if unknown:
        warnings.append(f"Ignoring unknown columns: {', '.join(unknown)}")
    left_out = [h for h in dict.fromkeys(norm_header) if h in export_only]
    if left_out:
        warnings.append(f"Export-only columns not imported: {', '.join(left_out)}")
    # Map canonical field name → column index in this file (first occurrence).
    col_index: dict[str, int] = {}
    for idx, h in enumerate(norm_header):
        if h in known and h not in col_index:
            col_index[h] = idx

    if "material" not in col_index:
        return _empty_preview(warnings + ["Required column 'material' is missing from the header."])

    # Pull the catalog and the existing-spool keys once; per-row colour
    # resolution and the duplicate soft-warn both match in memory rather than
    # issuing a SELECT per row.
    catalog = await _load_color_catalog(db)
    existing_keys = await _load_existing_spool_keys(db)
    linked_tags = await _load_linked_tags(db)
    # Tags of the file's earlier valid rows, to the row that carries them.
    file_tags: dict[tuple[str, str], int] = {}
    foreign_tray_uuids: list[int] = []

    def cell(row: list[str], field: str) -> str:
        idx = col_index.get(field)
        if idx is None or idx >= len(row):
            return ""
        value = row[idx]
        if escape_index is None:
            return _desanitize_legacy_cell(value.strip())
        if value.startswith("'"):
            escaped = escape_index < len(row) and field in row[escape_index].split()
            return value[1:] if escaped else value
        return value.strip()

    rows: list[ImportRowResult] = []
    valid = error = skipped = 0

    for row_number, raw_row in enumerate(reader, start=1):
        # Fully blank row (no non-empty cell) → skip silently.
        if not any(c.strip() for c in raw_row):
            rows.append(ImportRowResult(row_number=row_number, status="skipped", reason="Empty row"))
            skipped += 1
            continue

        material = cell(raw_row, "material")
        brand = cell(raw_row, "brand") or None
        color_name = cell(raw_row, "color_name") or None

        if not material:
            rows.append(
                ImportRowResult(
                    row_number=row_number,
                    status="error",
                    reason="material is required",
                    brand=brand,
                    color_name=color_name,
                )
            )
            error += 1
            continue

        data: dict = {"material": material}
        if brand:
            data["brand"] = brand
        if color_name:
            data["color_name"] = color_name

        row_error: str | None = None

        # The spool's number and label identity (C32): whether it keeps them is decided for
        # the whole file at once, after every row is read (``decide_numbers``).
        requested_id: int | None = None
        id_cell = cell(raw_row, "id")
        if id_cell:
            try:
                requested_id = int(id_cell)
            except ValueError:
                requested_id = 0
            if requested_id < 1:
                row_error = f"id must be a positive whole number (got '{id_cell}')"
            elif requested_id > _MAX_SPOOL_NUMBER:
                row_error = f"id must be at most {_MAX_SPOOL_NUMBER} (got '{id_cell}')"
        requested_label_identity: str | None = None
        identity_cell = cell(raw_row, "label_identity")
        if row_error is None and identity_cell:
            try:
                requested_label_identity = str(uuid.UUID(identity_cell))
            except ValueError:
                row_error = f"label_identity must be a UUID (got '{identity_cell}')"

        # Plain text passthrough columns.
        for field in (
            "subtype",
            "effect_type",
            "extra_colors",
            "note",
            "storage_location",
            "category",
            "material_number",
            "purchase_location",
            *_TAG_TEXT_COLUMNS,
        ):
            value = cell(raw_row, field)
            if value:
                data[field] = value

        for field in _TAG_ID_COLUMNS:
            if field in data:
                key = _tag_identity(field, data[field])
                if key:
                    data[field] = key
                else:
                    del data[field]
        # A tray UUID no Bambu tag can carry is left out, as the tag doors leave it out (upstream
        # 12e543b1b): stored, every spool of one filament type could share one id.
        if "tray_uuid" in data and not is_bambu_tray_uuid(data["tray_uuid"]):
            del data["tray_uuid"]
            foreign_tray_uuids.append(row_number)

        # One tag on two active spools makes the AMS pick either of them, so a tag already
        # linked, or repeated from an earlier row, fails the row, as link-tag answers 409.
        if row_error is None:
            row_error = _row_tag_conflict(data, linked_tags)
        if row_error is None:
            for field in _TAG_ID_COLUMNS:
                key = data.get(field)
                if key and (field, key) in file_tags:
                    row_error = f"{field} {key} is already on row {file_tags[(field, key)]}"
                    break

        # The tag and preset columns have no length limit in SpoolCreate; PostgreSQL refuses a
        # value longer than its column and would fail the whole import, so a cell that does not
        # fit is this row's error instead.
        if row_error is None:
            for field in _TAG_TEXT_COLUMNS:
                limit = getattr(Spool.__table__.c[field].type, "length", None)
                if limit and len(data.get(field, "")) > limit:
                    row_error = f"{field} is longer than {limit} characters"
                    break

        # Numeric columns: parse only if present, else leave to schema defaults.
        for field in _INT_COLUMNS:
            value = cell(raw_row, field)
            if value:
                try:
                    data[field] = int(value)
                except ValueError:
                    row_error = f"{field} must be a whole number (got '{value}')"
                    break
        if row_error is None:
            for field in _FLOAT_COLUMNS:
                value = cell(raw_row, field)
                if value:
                    try:
                        data[field] = float(_numeric_text(value, decimal))
                    except ValueError:
                        row_error = f"{field} must be a number (got '{value}')"
                        break

        if row_error is None:
            locked_cell = cell(raw_row, "weight_locked")
            if locked_cell:
                locked = _BOOL_VALUES.get(locked_cell.strip().lower())
                if locked is None:
                    row_error = f"weight_locked must be true or false (got '{locked_cell}')"
                else:
                    data["weight_locked"] = locked

        # Bounds check: weight_used must be within [0, label_weight]. The schema
        # accepts any float, so a negative or over-full value would otherwise be
        # imported silently. label_weight falls back to the schema default when
        # the CSV omits it.
        if row_error is None and "weight_used" in data:
            used = data["weight_used"]
            label = data.get("label_weight", _DEFAULT_LABEL_WEIGHT)
            if used < 0:
                row_error = f"weight_used cannot be negative (got {used})"
            elif used > label:
                row_error = f"weight_used ({used}) exceeds label_weight ({label})"

        # `last_used` is an ORM-only timestamp (not on SpoolCreate); parse it
        # here and apply it to the validated dict after the SpoolCreate gate.
        last_used: datetime | None = None
        if row_error is None:
            last_used_cell = cell(raw_row, "last_used")
            if last_used_cell:
                last_used = _parse_datetime(last_used_cell)
                if last_used is None:
                    row_error = f"last_used must be an ISO date/time (got '{last_used_cell}')"
        last_dried_at: datetime | None = None
        if row_error is None:
            last_dried_cell = cell(raw_row, "last_dried_at")
            if last_dried_cell:
                last_dried_at = naive_utc(_parse_datetime(last_dried_cell))
                if last_dried_at is None:
                    row_error = f"last_dried_at must be an ISO date/time (got '{last_dried_cell}')"

        resolved_color = False
        cross_material_color = False
        if row_error is None:
            # Colour precedence: explicit rgba wins; else resolve brand+name
            # from the catalog; else leave blank.
            rgba_cell = cell(raw_row, "rgba")
            if rgba_cell:
                normalized = _normalize_rgba(rgba_cell)
                if normalized is None:
                    row_error = f"rgba must be 6- or 8-char hex (got '{rgba_cell}')"
                else:
                    data["rgba"] = normalized
            else:
                resolved = _resolve_color(catalog, brand, color_name, material)
                if resolved is not None:
                    rgba_val, extra_val, effect_val, cross_material_color = resolved
                    data["rgba"] = rgba_val
                    # CSV-supplied extra_colors/effect_type take precedence over
                    # the catalog's; only fill from catalog when absent.
                    if extra_val and "extra_colors" not in data:
                        data["extra_colors"] = extra_val
                    if effect_val and "effect_type" not in data:
                        data["effect_type"] = effect_val
                    resolved_color = True

        if row_error is not None:
            rows.append(
                ImportRowResult(
                    row_number=row_number,
                    status="error",
                    reason=row_error,
                    material=material,
                    brand=brand,
                    color_name=color_name,
                )
            )
            error += 1
            continue

        # Final gate: SpoolCreate runs the same validators the form uses
        # (rgba pattern, extra_colors/effect_type normalisation, bounds).
        try:
            spool = SpoolCreate(**data)
        except ValidationError as exc:
            rows.append(
                ImportRowResult(
                    row_number=row_number,
                    status="error",
                    reason=_readable_validation_error(exc),
                    material=material,
                    brand=brand,
                    color_name=color_name,
                )
            )
            error += 1
            continue

        spool_data = spool.model_dump()
        # The file is the operator's statement: a used weight it states is kept against the
        # AMS remain% sync, unless the file says the spool is unlocked (`weight_locked`).
        if "weight_locked" not in data and (spool_data.get("weight_used") or 0) > 0:
            spool_data["weight_locked"] = True
        if last_used is not None:
            # last_used isn't a SpoolCreate field; graft it onto the persisted
            # dict so the ORM object carries it.
            spool_data["last_used"] = last_used
        if last_dried_at is not None:
            spool_data["last_dried_at"] = last_dried_at

        rows.append(
            ImportRowResult(
                row_number=row_number,
                status="valid",
                material=material,
                brand=brand,
                color_name=color_name,
                rgba=spool.rgba,
                resolved_color=resolved_color,
                cross_material_color=cross_material_color,
                duplicate_of_existing=_spool_key(material, brand, color_name) in existing_keys,
                requested_id=requested_id,
                requested_label_identity=requested_label_identity,
                spool=spool_data,
            )
        )
        valid += 1
        for field in _TAG_ID_COLUMNS:
            if data.get(field):
                file_tags[(field, data[field])] = row_number

    if foreign_tray_uuids:
        warnings.append(
            "tray_uuid left out on row(s) " + ", ".join(str(n) for n in foreign_tray_uuids) + ": not a Bambu tray UUID"
        )
    await decide_numbers(db, rows, warnings)

    return ImportPreview(
        columns=CSV_COLUMNS,
        total=valid + error + skipped,
        valid_count=valid,
        error_count=error,
        skipped_count=skipped,
        rows=rows,
        warnings=warnings,
    )


def _is_postgres(db: AsyncSession) -> bool:
    return db.get_bind().dialect.name == "postgresql"


async def highest_spool_number_given_out(db: AsyncSession) -> int:
    """The highest spool number this database has ever handed out, deleted spools included.

    A number is never handed out again (m261): the counter -- the AUTOINCREMENT row in
    SQLite's ``sqlite_sequence``, PostgreSQL's id sequence -- started above every number
    the database still remembered and never goes back. With ``MAX(id)`` beside it, it is
    the bound: only a number above it is free for an imported spool.
    """
    highest = (await db.execute(select(func.max(Spool.id)))).scalar() or 0
    if _is_postgres(db):
        state = await pg_sequences.sequence_state(db, Spool.__tablename__)
        return max(highest, state.issued if state is not None else 0)
    counter = (await db.execute(text("SELECT seq FROM sqlite_sequence WHERE name = 'spool'"))).scalar()
    return max(highest, counter or 0)


async def _label_identities_in_use(db: AsyncSession, identities: set[str]) -> set[str]:
    found: set[str] = set()
    wanted = sorted(identities)
    for start in range(0, len(wanted), 500):
        chunk = wanted[start : start + 500]
        rows = await db.execute(select(Spool.label_identity).where(Spool.label_identity.in_(chunk)))
        found.update(value for value in rows.scalars().all() if value)
    return found


async def decide_numbers(db: AsyncSession, rows: list[ImportRowResult], warnings: list[str]) -> None:
    """Keep each valid row's number when this install never handed it out (C32, upstream #3520).

    On a fresh install every number qualifies. A number given out here before -- a spool's
    that is still here or was deleted -- or one the file names twice would put two spools
    under one number, so that row gets a new one: one warning for all of them. So does a
    number more than ``_MAX_NUMBER_JUMP`` above this install's own: kept, it would raise the
    counter, which never goes back, close to the end of the column's range. A row that
    keeps its number keeps its label identity too, unless another spool here already has
    it or the file names it twice; its printed label then no longer proves the spool.
    Decides afresh from what the rows asked for, so it can run again under the write lock.
    """
    highest = await highest_spool_number_given_out(db)
    in_use = await _label_identities_in_use(
        db,
        {
            row.requested_label_identity
            for row in rows
            if row.status == "valid" and row.requested_id is not None and row.requested_label_identity
        },
    )
    numbers: set[int] = set()
    identities: set[str] = set()
    renumbered = relabelled = 0
    for row in rows:
        row.keeps_id = None
        row.keeps_label_identity = None
        if row.status != "valid" or row.requested_id is None:
            continue
        if row.requested_id <= highest or row.requested_id in numbers or row.requested_id > highest + _MAX_NUMBER_JUMP:
            renumbered += 1
            continue
        numbers.add(row.requested_id)
        row.keeps_id = row.requested_id
        identity = row.requested_label_identity
        if identity is None:
            continue
        if identity in in_use or identity in identities:
            relabelled += 1
            continue
        identities.add(identity)
        row.keeps_label_identity = identity
    if renumbered:
        warnings.append(
            f"{renumbered} spool(s) get a new id: their id is already used on this install, appears twice in "
            f"the file, or lies more than {_MAX_NUMBER_JUMP} above this install's numbers"
        )
    if relabelled:
        warnings.append(
            f"{relabelled} spool(s) keep their id but get a new label identity: it is already used on this install "
            "or appears twice in the file, so their printed labels have to be printed again"
        )


async def hold_spool_numbers(db: AsyncSession) -> None:
    """Take the spool table's write lock before the numbers are decided for an import.

    Between the decision and the insert, a spool created meanwhile would take the next
    number, which can be one the file keeps. SQLite: the writer, taken by a no-op UPDATE
    before anything is read (a WAL read snapshot cannot become the writer once another
    connection has written). PostgreSQL: a lock that holds every other insert into the
    table until this transaction ends. Both end with the import's commit.

    The file's tags are written too, so the import is one of the tag writes
    (``spool_tag_matcher.begin_tag_write``): on SQLite that is the same writer; on
    PostgreSQL its advisory key comes first, before the table lock -- a tag door
    holding the key and then updating a spool would otherwise wait on the table
    while the import waited on the key -- and the tags ``persist_import`` reads
    again are read under it (G04 review r2, L1).
    """
    from backend.app.services.spool_tag_matcher import begin_tag_write

    await begin_tag_write(db, Spool.__table__, 0)
    if _is_postgres(db):
        await db.execute(text("LOCK TABLE spool IN SHARE ROW EXCLUSIVE MODE"))


async def persist_import(db: AsyncSession, rows: list[ImportRowResult]) -> int:
    """Add the valid rows as spools, under the lock of :func:`hold_spool_numbers`. Does not commit.

    The numbers are decided again here: the preview's decision was read without the lock.
    Rows keeping their number go in first -- a row without one takes the next free number,
    which could be one a later row of the file still needs -- and then PostgreSQL's
    sequence is raised past them (SQLite's AUTOINCREMENT counter follows an explicit id
    by itself), so the next spool created is numbered after the import's highest.
    """
    # A tag linked between the preview and this lock fails its row now, as it would have in
    # the preview: two active spools never share a tag.
    linked_tags = await _load_linked_tags(db)
    for row in rows:
        if row.status == "valid" and row.spool is not None:
            conflict = _row_tag_conflict(row.spool, linked_tags)
            if conflict is not None:
                row.status, row.reason, row.spool = "error", conflict, None
    await decide_numbers(db, rows, [])
    valid = [row for row in rows if row.status == "valid" and row.spool is not None]
    kept = [row for row in valid if row.keeps_id is not None]
    # A tag that comes in with a spool leaves any archived spool still carrying it, as
    # link-tag recycles it.
    for field in _TAG_ID_COLUMNS:
        incoming = {row.spool[field] for row in valid if row.spool.get(field)}
        if incoming:
            column = getattr(Spool, field)
            archived = await db.execute(
                select(Spool).where(func.upper(column).in_(incoming), Spool.archived_at.is_not(None))
            )
            for old_spool in archived.scalars().all():
                setattr(old_spool, field, None)

    def spool_of(row: ImportRowResult) -> Spool:
        spool = Spool(**row.spool)
        if row.keeps_id is not None:
            spool.id = row.keeps_id
        if row.keeps_label_identity is not None:
            spool.label_identity = row.keeps_label_identity
        return spool

    for row in kept:
        db.add(spool_of(row))
    if kept:
        await db.flush()
        if _is_postgres(db):
            await pg_sequences.raise_to(
                db, Spool.__tablename__, max(row.keeps_id for row in kept), plain=True, required=True
            )
    for row in valid:
        if row.keeps_id is None:
            db.add(spool_of(row))
    return len(valid)


def csv_header() -> list[str]:
    """The CSV's header row: the export columns, then the text-escapes column the import reads back."""
    return [*export_columns(), _TEXT_ESCAPES_COLUMN]


def csv_rows(spools: list[Spool], *, decimal: str = "dot") -> Iterator[list[str]]:
    """The CSV's data rows, every cell already a string (escaped text, the chosen decimal mark).

    rgba is written without a leading `#`, matching the import-side
    normalisation, so export → import round-trips without transformation.
    `remaining` is derived (label_weight - weight_used) and `last_used` is
    written as ISO-8601; empty/None fields become empty cells.
    """
    columns = export_columns()
    numeric = _export_numeric_columns()
    for spool in spools:
        cells = []
        escaped_fields = []
        for col in columns:
            value = _cell_value(spool, col)
            if col in numeric:
                if decimal == "comma":
                    value = value.replace(".", ",")
            elif needs_csv_text_prefix(value):
                value = "'" + value
                escaped_fields.append(col)
            cells.append(value)
        yield [*cells, " ".join(escaped_fields)]


def xlsx_header() -> list[str]:
    """The spreadsheet's header row: the CSV's columns without its text-escapes column."""
    return export_columns()


def xlsx_rows(spools: list[Spool]) -> Iterator[list[Any]]:
    """The spreadsheet's rows: number columns as numbers (empty is no value), the rest as the CSV's text.

    No text is prefixed: a spreadsheet cell is written as a string, never read as a formula.
    """
    columns = export_columns()
    numeric = _export_numeric_columns()
    for spool in spools:
        row: list[Any] = []
        for col in columns:
            value = _cell_value(spool, col)
            if col in numeric:
                if value == "":
                    row.append(None)
                else:
                    number = float(value)
                    row.append(int(number) if number.is_integer() else number)
            else:
                row.append(value or None)
        yield row


def serialize(spools: list[Spool], *, delimiter: str = "comma", decimal: str = "dot", bom: bool = False) -> bytes:
    """Render spools to CSV bytes: the importable columns, then every other spool field.

    The locale knobs mirror the import options: ``delimiter`` and ``decimal``
    make the file open as columns-and-numbers in a European-locale
    spreadsheet, and ``bom`` prepends the UTF-8 BOM — the only thing that
    makes Windows Excel read UTF-8 as UTF-8 instead of mojibake. The export
    door writes the same header and rows through ``table_export``.
    """
    output = io.StringIO()
    writer = csv.writer(output, delimiter=_DELIMITER_BY_NAME.get(delimiter, ","))
    writer.writerow(csv_header())
    writer.writerows(csv_rows(spools, decimal=decimal))
    return output.getvalue().encode("utf-8-sig" if bom else "utf-8")


def _desanitize_legacy_cell(value: str) -> str:
    """Read the original markerless spool CSV format using its original prefix rule."""
    if value.startswith("'") and value[1:].startswith(_LEGACY_TEXT_PREFIXES):
        return value[1:]
    return value


def _cell_value(spool: Spool, col: str) -> str:
    """Render one spool field for export. Handles the derived `remaining`
    column and ISO-formats `last_used`; everything else is str() of the value."""
    if col == "remaining":
        # Derived for display: label_weight - weight_used, clamped at 0.
        return str(max(0, round((spool.label_weight or 0) - (spool.weight_used or 0))))
    value = getattr(spool, col, None)
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    # Whole-number floats (weight_used, cost_per_kg) export as ints — "300",
    # not "300.0" — for a cleaner, human-friendly CSV. import re-parses fine.
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


async def write_spool_export(db: AsyncSession, req) -> tuple[Path, str]:
    """Every spool the inventory list's filters match, into a scratch file (``table_export``).

    The CSV is ``serialize``'s, byte for byte — the importer reads it back,
    escapes included, so its cells go out verbatim. The spreadsheet carries the
    same columns with numbers as numbers. ``req`` is a ``SpoolExportRequest``.
    """
    from backend.app.services import inventory_service

    filters = await inventory_service.build_spool_filters(
        db,
        archived=req.archived,
        usage=req.usage,
        material=req.material,
        brand=req.brand,
        colors=req.colors or None,
        color_rgbas=req.color_rgbas or None,
        category=req.category,
        material_number=req.material_number,
        catalog_id=req.catalog_id,
        location_id=req.location_id,
        stock=req.stock,
        assigned=req.assigned,
        q=req.q,
    )
    spools = await inventory_service.list_spools(db, filters=filters)
    if req.format == "xlsx":
        writer = table_export.TableWriter(req, xlsx_header(), sheet_title="Spools")
        rows = xlsx_rows(spools)
    else:
        writer = table_export.TableWriter(req, csv_header(), sheet_title="Spools", text="verbatim")
        rows = csv_rows(spools, decimal=req.decimal)
    try:
        for row in rows:
            writer.write(row)
    except BaseException:
        writer.discard()
        raise
    # Date-stamped so repeat exports don't overwrite each other in the browser's download folder.
    return writer.finish(), f"bamdude_inventory_{datetime.now(timezone.utc).strftime('%Y%m%d')}.{req.format}"
