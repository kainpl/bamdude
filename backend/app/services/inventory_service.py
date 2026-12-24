"""Spool list/update logic extracted from `api/routes/inventory.py` (behavior-preserving)
so it can be called directly — not only through HTTP — by the cloud portal's remote-op
registry (see docs/superpowers/sdd/2026-08-28-cloud-portal-phase2-remote-inventory-agent).
"""

import re
from typing import Any

from sqlalchemy import Integer, Numeric, String, and_, case, cast, false, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import raiseload, selectinload

from backend.app.core.db_dialect import is_postgres
from backend.app.models.location import Location
from backend.app.models.printer import Printer
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.schemas.spool import SpoolUpdate
from backend.app.services.location_service import prepare_internal_spool_payload


class SpoolNotFoundError(Exception):
    """No spool with the given id."""


# ── Server-driven list: shared filter/sort core (task 1, 2026-08-29) ────────
#
# Mirrors ``ArchiveService.list_archives``'s shape: :func:`build_spool_filters`
# returns a plain list of SQLAlchemy conditions ANDed together, the SAME list
# driving both the page query and the count. Every param below ports one row
# of the predicate table in
# ``docs/superpowers/plans/2026-08-29-server-driven-lists-spools.md`` — that
# table quotes the deleted client code (``InventoryPage.tsx``) as the
# behavioral spec. Port exactly.
#
# Task 2/3 (ids/facets/groups endpoints) share this same builder — it is
# deliberately the ONLY place these predicates are expressed.

# The raw columns ``q`` always matches against, whatever the naming template
# says. The first six are the client's old search fallback
# (InventoryPage.tsx:1270-1276); ``id`` and ``lot`` were added 2026-09-01
# because an operator looks a spool up by the number written on it and neither
# was reachable from the box — the same haystack ``AssignSpoolModal`` has always
# searched (``${spool.id} ${displayName}``). Substring, like every other column:
# "5" finds 5, 15 and 50, and that is what a search box does.
#
# ⚠️ These are a FLOOR, not the whole search — the display name itself is
# composed in SQL and matched too, see :func:`_display_name_expr`. Narrowing the
# naming template must never cost you search reach you had.
_SEARCH_COLUMNS = (
    Spool.brand,
    Spool.material,
    Spool.color_name,
    Spool.subtype,
    Spool.note,
    Spool.slicer_filament_name,
    cast(Spool.id, String),
    cast(Spool.lot, String),
    Spool.material_number,
)


# ── The naming template, composed in SQL (2026-09-01) ───────────────────────
#
# The spool list shows a name built from a user-configurable template
# (Settings → Inventory), and the search box used to match against that name,
# character for character, in the browser. The server-driven rewrite could not
# — so ``q`` degraded to the raw columns above, and a template mentioning
# anything else (an id, a lot, a diameter) became unsearchable while staying
# perfectly visible. The template is a SETTING, though, which the server can
# read; so it is interpolated into a concatenation here and matched like any
# other column.
#
# ⚠️ **This is the THIRD renderer of one vocabulary** — ``spoolName.ts`` draws
# the name, ``label_context.spool_context`` prints it, and this one searches it.
# The keys are pinned against ``label_template.NAMING_PLACEHOLDERS`` by a test,
# so a placeholder added there without an expression here FAILS rather than
# quietly going unsearchable. ``spool_usage_service`` reuses the same expression
# over its joined ``Spool`` — the History view shows the same name.
#
# ⚠️ It is deliberately a SUPERSET of the rendered name, not an equal: orphan
# separators are not dropped and whitespace is not collapsed. That direction is
# safe — every token the eye can see is still in the string — and the tokenised
# search makes the whitespace difference unobservable, because a token never
# contains a space to be collapsed. The one honest gap is a token straddling a
# formatted number and a template literal ("1kg" where SQL renders "1.0" + "kg"):
# the numbers are formatted by the database here and by Python over there.

_TEMPLATE_TOKEN = re.compile(r"\{([a-z_0-9]+)\}")

#: The template used when the setting is empty — the same default
#: ``AppSettings.spool_display_template`` and the frontend both carry. The
#: subtype is in it (audit D3): PLA, PLA Matte and PLA Wood of one colour are
#: different filaments and were named alike on every screen.
DEFAULT_SPOOL_DISPLAY_TEMPLATE = "{brand} {material} {subtype} {color_name}"


def _as_text(expr):
    """Cast to TEXT and make NULL an empty string.

    ⚠️ Both halves are load-bearing. ``NULL || 'x'`` is NULL on SQLite AND on
    PostgreSQL, so a single NULL piece would turn the whole composed name into
    NULL and the ``ilike`` would never match — one spool with no lot would make
    every spool unfindable.
    """
    return func.coalesce(cast(expr, String), "")


def _display_name_columns() -> dict[str, Any]:
    """Every naming placeholder as a TEXT expression.

    Mirrors ``label_context.spool_context``'s formatting closely enough for
    substring matching; where the two differ it is in trailing zeros a database
    keeps and Python strips ("1.0" vs "1"), which a search for the number itself
    still finds.
    """
    net = net_weight_expr()
    return {
        "id": _as_text(Spool.id),
        "brand": _as_text(Spool.brand),
        "material": _as_text(Spool.material),
        "subtype": _as_text(Spool.subtype),
        "color_name": _as_text(Spool.color_name),
        "slicer_filament_name": _as_text(Spool.slicer_filament_name),
        "note": _as_text(Spool.note),
        "label_weight_g": _as_text(cast(func.round(Spool.label_weight), Integer)),
        "label_weight_kg": _as_text(func.round(cast(Spool.label_weight, Numeric) / 1000, 2)),
        "remaining_g": _as_text(cast(func.round(net), Integer)),
        "remaining_kg": _as_text(func.round(cast(net, Numeric) / 1000, 2)),
        "remaining_pct": _as_text(cast(func.round(_remaining_pct_expr()), Integer)) + literal("%"),
        "color_hex": func.coalesce(literal("#") + func.upper(func.substr(Spool.rgba, 1, 6)), ""),
        "color_hex_all": _as_text(Spool.rgba) + func.coalesce(literal(",") + Spool.extra_colors, ""),
        "cost_per_kg": _as_text(func.round(cast(Spool.cost_per_kg, Numeric), 2)),
        # ⚠️ Not strftime/to_char — those are dialect-specific. A plain cast
        # renders "2026-04-15 00:00:00" on both backends, which CONTAINS the
        # "YYYY-MM-DD" the label prints, and containment is all a search needs.
        "purchase_date": _as_text(Spool.purchase_date),
        "filament_diameter": _as_text(Spool.filament_diameter),
        "lot": _as_text(Spool.lot),
        "material_number": _as_text(Spool.material_number),
    }


def _padded_id_text():
    """The spool number as ten digits (2³¹ − 1 has ten): the last ten characters
    of ``'0000000000' || id``. ``substr`` and ``length`` read the same on SQLite
    and PostgreSQL, which share neither ``lpad`` nor ``printf``."""
    digits = cast(Spool.id, String)
    return func.substr(literal("0000000000") + digits, func.length(digits) + 1)


def display_name_expr(template: str | None, *, padded_id: bool = False):
    """The naming template as one concatenated TEXT expression, or ``None`` when
    there is nothing to compose.

    An unknown placeholder survives verbatim — the same choice
    ``label_template.resolve`` and the frontend both make, so a typo shows up as
    ``{colour_name}`` in the name AND is findable by searching for it, rather
    than being a silent gap in two places that disagree.

    ``padded_id`` writes ``{id}`` as ten digits, for ordering only (see
    :func:`spool_tiebreak`): a name that carries the number then puts #2 before
    #10. What a person sees and searches keeps the plain number.
    """
    text = (template or "").strip() or DEFAULT_SPOOL_DISPLAY_TEMPLATE
    columns = _display_name_columns()
    if padded_id:
        columns["id"] = _padded_id_text()

    parts: list[Any] = []
    # One capturing group, so split() alternates literal, key, literal, key…
    for index, chunk in enumerate(_TEMPLATE_TOKEN.split(text)):
        if index % 2 == 1:
            parts.append(columns.get(chunk) if chunk in columns else literal("{" + chunk + "}"))
        elif chunk:
            parts.append(literal(chunk))

    if not parts:
        return None

    composed = parts[0]
    for part in parts[1:]:
        composed = composed + part
    return composed


def template_shows_spool_id(template: str | None) -> bool:
    """Does the naming template carry the spool number (``{id}``)?"""
    return "id" in _TEMPLATE_TOKEN.findall((template or "").strip() or DEFAULT_SPOOL_DISPLAY_TEMPLATE)


def spool_tiebreak(template: str | None) -> list:
    """What a spool order leaves equal, always ascending (owner, 2026-11-27).

    By the name the template composes when it carries the spool number,
    otherwise by the number; ``Spool.id`` closes it either way, because a paged
    list needs one place for every row. The Filaments page's comparator
    (``InventoryPage.compareSpools``) breaks ties the same way.
    """
    if template_shows_spool_id(template):
        return [func.lower(display_name_expr(template, padded_id=True)).asc(), Spool.id.asc()]
    return [Spool.id.asc()]


# ``#123`` — the number on a spool's label — names that spool exactly.
_ID_TOKEN = re.compile(r"#(\d+)")
_MAX_ID = 2**31 - 1


def _token_spool_id(token: str) -> int | None:
    """The spool id a ``#<digits>`` token names, else None (``#A7`` is text)."""
    match = _ID_TOKEN.fullmatch(token)
    return int(match.group(1)) if match else None


def exact_spool_id(q: str | None) -> int | None:
    """The spool a query asks for by number and nothing else — ``#123`` alone.

    That is the query the assignment picker answers past the slot's material
    filter, and explains when it finds nothing."""
    tokens = (q or "").split()
    return _token_spool_id(tokens[0]) if len(tokens) == 1 else None


def spool_search_filters(q: str | None, template: str | None) -> list:
    """The spool search, one filter per token — every search of spools uses it.

    Tokenised ilike: each token must match AT LEAST ONE column (OR), and every
    token must match SOMETHING (AND across tokens) — so "SUN Bl" finds a
    SUNLU-brand Black spool. The composed DISPLAY NAME is one of those columns
    (2026-09-01), which is what makes a token spanning two fields ("LU PET")
    match the way it did when the search ran over the rendered name.

    ⚠️ The raw fields are searched too, whatever the template (audit D3): the
    template is the operator's to change and only DISPLAY may hang on it. The
    assignment picker searched the composed name alone, so with the default
    template "Matte" found nothing, and without ``{brand}`` in it no brand did.
    ``%`` and ``_`` in a token are literal characters, not wildcards.

    A token ``#<digits>`` is the spool of that id and no other (upstream
    632930f02): the number an operator reads off the label. It does not lean on
    the template; a bare number stays a substring search. One thing is kept
    beside it: a ``#`` the operator's own template writes in front of something
    else (``#{lot}``) is text on screen, and what is on screen stays findable —
    there the token also matches the composed name. ``#{id}`` needs no such
    help: the id match is that text.
    """
    if not q or not q.strip():
        return []
    composed = display_name_expr(template)
    columns = (*_SEARCH_COLUMNS, composed) if composed is not None else _SEARCH_COLUMNS
    filters = []
    for token in q.strip().split():
        spool_id = _token_spool_id(token)
        if spool_id is not None:
            # Past the column's range no row can match; never a bind overflow.
            by_id = Spool.id == spool_id if spool_id <= _MAX_ID else false()
            if composed is not None and "#" in (template or "").replace("#{id}", ""):
                by_id = or_(by_id, composed.ilike(f"%{token}%", escape="\\"))
            filters.append(by_id)
            continue
        escaped = token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        filters.append(or_(*(col.ilike(f"%{escaped}%", escape="\\") for col in columns)))
    return filters


async def spool_display_template(db: AsyncSession) -> str:
    """The operator's naming template, or the default when unset — the ONE
    reader of the setting, so the default reaches every name (list, labels,
    search) and a route never reads the setting raw."""
    # Deferred: the settings accessor lives in the routes package, and a
    # module-level import here would point a service at a router.
    from backend.app.api.routes.settings import get_setting

    return (await get_setting(db, "spool_display_template") or "").strip() or DEFAULT_SPOOL_DISPLAY_TEMPLATE


# The legacy default ordering list_spools has always used — kept as its own
# constant so the legacy branch (filters=None) and the new-path fallback
# (unrecognized/omitted sort_by) can share it without risking drift.
_DEFAULT_ORDER = (Spool.material, Spool.brand, Spool.color_name)


def net_weight_expr():
    """``max(0, label_weight - weight_used)`` as a portable CASE.

    Not ``func.max(0, ...)`` — SQLite's multi-arg ``max()`` is a scalar
    function, but PostgreSQL's ``MAX`` is aggregate-only and has no such
    overload; ``func.max(0, X)`` would 500 on Postgres alone. CASE is
    identical on both dialects.
    """
    diff = Spool.label_weight - Spool.weight_used
    return case((diff < 0, 0), else_=diff)


def _remaining_pct_expr():
    """0..100 remaining-percent, 0 when ``label_weight<=0`` — the ``lowstock``
    usage filter's scale (matches ``_warn_if_low_stock``'s arithmetic in
    ``usage_tracker.py`` exactly: a low-stock notification that disagreed with
    this filter would be worse than neither existing)."""
    net = net_weight_expr()
    return case((Spool.label_weight <= 0, 0), else_=(net * 100.0 / Spool.label_weight))


def _remaining_ratio_expr():
    """0..1 remaining ratio, 0 when ``label_weight<=0`` — the ``remaining``
    sort key's scale (distinct from the lowstock filter's 0..100 percent)."""
    net = net_weight_expr()
    return case((Spool.label_weight <= 0, 0), else_=(net * 1.0 / Spool.label_weight))


def _weight_check_expr():
    """``CASE WHEN last_scale_weight IS NULL THEN -1 ELSE abs(last_scale_weight
    - (net + core_weight)) END`` — port of columnSortValues.weight_check."""
    net = net_weight_expr()
    expected_gross = net + Spool.core_weight
    return case((Spool.last_scale_weight.is_(None), -1), else_=func.abs(Spool.last_scale_weight - expected_gross))


# The nullable DATETIME sort columns — can't be ``func.coalesce(col, "")``
# like the nullable TEXT columns below (a timestamp/text CASE type mismatch
# 500s on PostgreSQL); the equivalent "NULL sorts as the smallest value" is
# instead applied at ORDER BY time via ``.nulls_first()``/``.nulls_last()``
# (see :func:`_spool_order_by`) — same final row order the client's ``|| ''``
# fallback produces (an empty string is lexicographically smaller than any
# ISO datetime string, so it always sorts first on asc / last on desc; NULL
# pinned first/last is the identical outcome). ``added_time`` -> created_at is
# NOT NULL (server_default), so it's deliberately excluded here.
_DATETIME_NULLABLE_SORT_KEYS = frozenset({"purchase_date", "encode_time", "last_used_time", "last_dried"})


def _spool_sort_columns() -> dict[str, Any]:
    """The FULL ``columnSortValues`` port (InventoryPage.tsx:514-565), minus
    ``display_name`` and ``location`` (both handled specially — see
    :func:`_spool_order_by`) and ``rgba``/``color_combined`` (operator ruling
    2026-08-29: the frontend remaps a swatch-header click to
    ``sort_by=color_name`` instead — the server never learns an rgba key).

    Nullable TEXT columns are coalesced to ``""`` (mirrors the client's
    ``s.field || ''`` fallback exactly — review finding 5) so NULL placement
    stops being dialect-dependent (SQLite defaults NULLS FIRST on asc,
    PostgreSQL defaults NULLS LAST — the same request would order differently
    per backend otherwise). Numeric nullable columns already coalesce to
    ``0`` (unchanged, matches the client's ``?? 0``). The 3 nullable
    DATETIME columns can't take the same treatment — see
    :data:`_DATETIME_NULLABLE_SORT_KEYS`.

    ⚠️ Deliberately NOT wrapped in ``func.lower()`` here: ``material``,
    ``subtype``, ``brand``, ``slicer_filament``, ``purchase_location``,
    ``note``, ``data_origin``, ``tag_type`` sort case-sensitively today
    (review finding 2) — ADJUDICATED DEFERRED 2026-08-29 as the same
    SQLite-collation class the operator has ruled gets solved once for every
    server-driven list at stage C, not per-list here. Do not add ``lower()``
    to these without re-opening that ruling.
    """
    net = net_weight_expr()
    return {
        "id": Spool.id,
        "added_time": Spool.created_at,
        "purchase_date": Spool.purchase_date,
        "encode_time": Spool.encode_time,
        "last_used_time": Spool.last_used,
        "last_dried": Spool.last_dried_at,
        "material": Spool.material,
        "subtype": func.coalesce(Spool.subtype, ""),
        "color_name": func.coalesce(func.lower(Spool.color_name), ""),
        "brand": func.coalesce(Spool.brand, ""),
        "slicer_filament": func.coalesce(Spool.slicer_filament_name, Spool.slicer_filament, ""),
        "storage_location": func.coalesce(func.lower(Spool.storage_location), ""),
        "purchase_location": func.coalesce(Spool.purchase_location, ""),
        "material_number": func.coalesce(Spool.material_number, ""),
        "label_weight": Spool.label_weight,
        "net": net,
        "gross": net + Spool.core_weight,
        "used": Spool.weight_used,
        "remaining": _remaining_ratio_expr(),
        "note": func.coalesce(Spool.note, ""),
        "data_origin": func.coalesce(Spool.data_origin, ""),
        "tag_type": func.coalesce(Spool.tag_type, ""),
        # ``''`` is unconfigured, same as the ``stock`` FILTER just above (and
        # the client's ``s.slicer_filament ? 1 : 0`` extractor) — review
        # finding 4: this used to disagree with both.
        "stock": case((and_(Spool.slicer_filament.isnot(None), Spool.slicer_filament != ""), 1), else_=0),
        "spool_name": func.coalesce(Spool.core_weight_catalog_id, 0),
        "cost_per_kg": func.coalesce(Spool.cost_per_kg, 0),
        "filament_diameter": Spool.filament_diameter,
        "lot": func.coalesce(Spool.lot, 0),
        "weight_check": _weight_check_expr(),
    }


def _spool_order_by(
    sort_by: str | None, condition_values: dict[int, float] | None = None, template: str | None = None
) -> tuple[list, bool]:
    """Resolve ``sort_by`` (``<column>_asc``/``<column>_desc``) into ORDER BY
    clauses, plus whether the assignment/printer join is needed (``location``
    sort only).

    Falls back to the legacy default ordering (plus the tiebreak below) on a
    missing or unrecognized value — same permissive-fallback convention as
    ``ArchiveService.list_archives`` / the library file list (a stale
    bookmark should still open the page, not 400).

    ⚠️ ALWAYS ends in :func:`spool_tiebreak`, ascending whatever the primary
    direction (owner, 2026-11-27) — this list PAGES, and rows sharing a sort
    key have no defined order between two queries otherwise.
    """
    tiebreak = spool_tiebreak(template)

    if not sort_by:
        return [*_DEFAULT_ORDER, *tiebreak], False

    sort_key, _, sort_dir = sort_by.rpartition("_")
    if sort_dir not in ("asc", "desc"):
        return [*_DEFAULT_ORDER, *tiebreak], False

    if sort_key in {"temperature", "humidity", "battery"} and condition_values is not None:
        # Values are one live snapshot for this request, keyed by the spool's
        # catalog location. SQL orders the whole filtered set before LIMIT /
        # OFFSET, so spools on later pages can move to page one correctly.
        value = case(condition_values, value=Spool.location_id, else_=None) if condition_values else literal(None)
        clause = value.asc().nulls_last() if sort_dir == "asc" else value.desc().nulls_last()
        return [clause, *tiebreak], False

    if sort_key == "location":
        # OPERATOR RULING 2026-08-29: implemented server-side (the operator
        # uses it constantly). ``outerjoin(SpoolAssignment).outerjoin(Printer)``
        # via :func:`_join_first_assignment` — same grouping the client's
        # label produced (shelf spools first, then printer -> unit -> slot),
        # tuple order replacing lexicographic order.
        if sort_dir == "asc":
            clauses = [
                func.coalesce(Printer.name, "").asc(),
                SpoolAssignment.ams_id.asc().nulls_first(),
                SpoolAssignment.tray_id.asc(),
            ]
        else:
            clauses = [
                func.coalesce(Printer.name, "").desc(),
                SpoolAssignment.ams_id.desc().nulls_last(),
                SpoolAssignment.tray_id.desc(),
            ]
        return [*clauses, *tiebreak], True

    if sort_key == "display_name":
        # Composite (material, brand, color_name) — the template sort
        # approximates the client's formatted display name (spec-accepted).
        cols = (Spool.material, Spool.brand, Spool.color_name)
        clauses = [c.asc() for c in cols] if sort_dir == "asc" else [c.desc() for c in cols]
        return [*clauses, *tiebreak], False

    column = _spool_sort_columns().get(sort_key)
    if column is None:
        return [*_DEFAULT_ORDER, *tiebreak], False

    if sort_key in _DATETIME_NULLABLE_SORT_KEYS:
        # These 3 can't be coalesced to "" like the TEXT columns (a
        # timestamp/text CASE 500s on PostgreSQL) — nulls_first()/
        # nulls_last() produces the same final ordering the client's ``|| ''``
        # fallback does (NULL pinned as the smallest value) without a type
        # mismatch (review finding 5).
        clause = column.asc().nulls_first() if sort_dir == "asc" else column.desc().nulls_last()
    else:
        clause = column.asc() if sort_dir == "asc" else column.desc()
    return [clause, *tiebreak], False


# ── The operator's spool order (Settings → Filament) ────────────────────────
#
# A chain of «field + direction» levels the operator arranges, stored as one
# setting: ``material_asc,brand_asc,net_asc``. It orders the slot-assignment
# picker, and the Filaments list whenever no column is chosen. Empty = each
# list keeps the order it always had.
#
#: The fields a level may name. Each is a key of :func:`_spool_sort_columns`,
#: except ``display_name`` — the name the naming template composes (owner,
#: 2026-11-15: the operator sorts by the name they see; the template still
#: decides nothing but that name and its place in this one order).
SPOOL_ORDER_KEYS: tuple[str, ...] = (
    "display_name",
    "material",
    "subtype",
    "brand",
    "color_name",
    "slicer_filament",
    "net",
    "remaining",
    "used",
    "label_weight",
    "added_time",
    "purchase_date",
    "last_used_time",
    "last_dried",
    "storage_location",
    "cost_per_kg",
    "lot",
    "material_number",
    "id",
)


def parse_spool_sort_order(text: str | None) -> list[tuple[str, str]]:
    """The stored chain as ``(field, direction)`` levels.

    Tolerant on purpose: an unknown field, a direction that is neither ``asc``
    nor ``desc`` and a field named a second time are dropped, so a setting
    written by an older or newer build still orders the list by what it can.
    """
    levels: list[tuple[str, str]] = []
    seen: set[str] = set()
    for chunk in (text or "").split(","):
        key, _, direction = chunk.strip().rpartition("_")
        if key in SPOOL_ORDER_KEYS and direction in ("asc", "desc") and key not in seen:
            seen.add(key)
            levels.append((key, direction))
    return levels


def spool_order_clauses(levels: list[tuple[str, str]], template: str | None) -> list:
    """ORDER BY for a chain, ending in a ``Spool.id DESC`` tiebreak (unless the chain orders by id itself) so
    every row of a paged list has one place."""
    columns = _spool_sort_columns()
    clauses = []
    for key, direction in levels:
        if key == "display_name":
            column = func.lower(display_name_expr(template))
        else:
            column = columns[key]
        if key in _DATETIME_NULLABLE_SORT_KEYS:
            clauses.append(column.asc().nulls_first() if direction == "asc" else column.desc().nulls_last())
        else:
            clauses.append(column.asc() if direction == "asc" else column.desc())
    if not any(key == "id" for key, _ in levels):
        clauses.append(Spool.id.desc())
    return clauses


async def spool_default_order(db: AsyncSession) -> list | None:
    """The operator's order as ORDER BY clauses, or ``None`` when none is set — the ONE reader of the setting."""
    from backend.app.api.routes.settings import get_setting

    levels = parse_spool_sort_order(await get_setting(db, "spool_sort_order"))
    if not levels:
        return None
    return spool_order_clauses(levels, await spool_display_template(db))


def _join_first_assignment(query):
    """Outerjoin each spool to its FIRST assignment (lowest id) and that
    assignment's printer — for the ``location`` sort only.

    ⚠️ ``SpoolAssignment``'s only UniqueConstraint is ``(printer_id, ams_id,
    tray_id)`` — a SLOT, not a spool — and ``assign_spool`` (routes/inventory.py)
    only ever de-dupes the TARGET slot, never a spool's other assignments. A
    spool can therefore end up with more than one assignment row (stale data,
    or a race), and a naive ``outerjoin(SpoolAssignment)`` would duplicate
    that spool's row in a paged list. Joining through a GROUP BY
    MIN(id)-per-spool subquery first picks exactly one deterministic
    assignment per spool, so this can never duplicate a row regardless of how
    many assignments a spool has.
    """
    first_assignment = (
        select(
            SpoolAssignment.spool_id.label("spool_id"),
            func.min(SpoolAssignment.id).label("min_assignment_id"),
        )
        .group_by(SpoolAssignment.spool_id)
        .subquery()
    )
    query = query.outerjoin(first_assignment, first_assignment.c.spool_id == Spool.id)
    query = query.outerjoin(SpoolAssignment, SpoolAssignment.id == first_assignment.c.min_assignment_id)
    query = query.outerjoin(Printer, Printer.id == SpoolAssignment.printer_id)
    return query


async def build_spool_filters(
    db: AsyncSession,
    *,
    archived: str | None = None,
    usage: str | None = None,
    material: str | None = None,
    brand: str | None = None,
    colors: list[str] | None = None,
    color_rgbas: list[str] | None = None,
    category: str | None = None,
    material_number: str | None = None,
    catalog_id: int | None = None,
    location_id: str | None = None,
    stock: str | None = None,
    assigned: str | None = None,
    q: str | None = None,
) -> list:
    """The shared WHERE-clause list for list/count/ids/facets/groups.

    Every param is optional and additive (AND'ed together); omitting a param
    applies no filter for that dimension — mirrors
    ``ArchiveService.list_archives``. Port table:
    ``docs/superpowers/plans/2026-08-29-server-driven-lists-spools.md``.

    ``location_id`` is a ``str`` (not ``int``) because it carries a sentinel:
    ``"__none__"`` means "no location at all" (matches ``category``'s same
    sentinel convention), and a numeric string otherwise resolves to the FK +
    legacy-text-fallback predicate below.
    """
    filters: list = []

    if archived == "active":
        filters.append(Spool.archived_at.is_(None))
    elif archived == "archived":
        filters.append(Spool.archived_at.isnot(None))

    if usage == "used":
        filters.append(Spool.weight_used > 0)
    elif usage == "new":
        filters.append(Spool.weight_used == 0)
    elif usage == "lowstock":
        # Reuse usage_tracker's tested resolver rather than re-deriving the
        # global-setting-with-fallback logic here — a low-stock filter that
        # disagrees with the low-stock NOTIFICATION would be worse than either
        # alone. Local import: usage_tracker is a large module with its own
        # import surface, and every OTHER filter branch here never needs it.
        from backend.app.services.usage_tracker import _global_low_stock_threshold

        global_threshold = await _global_low_stock_threshold(db)
        threshold = func.coalesce(Spool.low_stock_threshold_pct, global_threshold)
        filters.append(_remaining_pct_expr() < threshold)

    if material:
        filters.append(Spool.material == material)

    if brand:
        filters.append(Spool.brand == brand)

    if colors or color_rgbas:
        # Raw (color_name, rgba) pairs — the client resolves the catalog
        # display name and sends back whichever raw values resolve to it
        # (facets endpoint, task 2). Resolution stays client-side, where the
        # catalog lives (ColorCatalogProvider) — see the plan's colour design.
        color_clauses = []
        if colors:
            color_clauses.append(Spool.color_name.in_(colors))
        if color_rgbas:
            color_clauses.append(and_(Spool.color_name.is_(None), Spool.rgba.in_(color_rgbas)))
        filters.append(or_(*color_clauses))

    if category == "__none__":
        filters.append(or_(Spool.category.is_(None), Spool.category == ""))
    elif category:
        # Trim BOTH sides: the facets endpoint advertises TRIMMED options
        # (' Production' and 'Production' are one dropdown entry — mirroring
        # the client's ``.map(c?.trim())``), so the filter must match what the
        # facet advertised, or a padded-category spool (the CSV-import shape)
        # contributes an option that matches nothing and list/count/ids
        # disagree with facets. This deliberately DIVERGES from the deleted
        # client's own wart (dropdown trimmed, filter exact-matched) — the API
        # contract must be self-consistent (T2 review, minor 1).
        filters.append(func.trim(Spool.category) == category.strip())

    # Same contract as ``category``: the facet advertises trimmed values and
    # ``__none__`` is "no number at all".
    if material_number == "__none__":
        filters.append(or_(Spool.material_number.is_(None), func.trim(Spool.material_number) == ""))
    elif material_number:
        filters.append(func.trim(Spool.material_number) == material_number.strip())

    if catalog_id is not None:
        filters.append(Spool.core_weight_catalog_id == catalog_id)

    if location_id == "__none__":
        filters.append(
            and_(
                Spool.location_id.is_(None),
                or_(Spool.storage_location.is_(None), func.trim(Spool.storage_location) == ""),
            )
        )
    elif location_id is not None:
        loc_id_int = int(location_id)
        loc_name = (await db.execute(select(Location.name).where(Location.id == loc_id_int))).scalar_one_or_none()
        if loc_name:
            # ⚠️ Fold BOTH sides with the SAME function (SQL ``lower()``), never
            # SQL lower() on the column vs Python ``.lower()`` on the literal —
            # SQLite's built-in ``lower()`` folds ASCII only (Cyrillic passes
            # through unchanged), so a Python-folded literal compared against a
            # SQL-folded column silently never matches a byte-identical
            # non-ASCII location name (review finding 1, measured on SQLite
            # 3.49.1: ``lower('Полиця A')`` stays `'Полиця a'`). Folding both
            # sides through the same ``func.lower()`` keeps identical-case
            # matches working regardless of script; only a pure case
            # difference in non-ASCII text ("ПОЛИЦЯ" vs stored "Полиця") is
            # inherently unreachable via SQL ``lower()`` on SQLite — the
            # historical client behaviour for ASCII-only folding, not a new
            # regression.
            filters.append(
                or_(
                    Spool.location_id == loc_id_int,
                    and_(
                        Spool.location_id.is_(None),
                        func.lower(func.trim(Spool.storage_location)) == func.lower(loc_name.strip()),
                    ),
                )
            )
        else:
            # No location with this id — only the FK branch can ever match
            # (there is no resolved name for the legacy-text fallback to
            # compare against), which correctly yields zero rows for a bogus id.
            filters.append(Spool.location_id == loc_id_int)

    if stock == "stock":
        filters.append(or_(Spool.slicer_filament.is_(None), Spool.slicer_filament == ""))
    elif stock == "configured":
        filters.append(and_(Spool.slicer_filament.isnot(None), Spool.slicer_filament != ""))

    if assigned == "assigned":
        filters.append(select(SpoolAssignment.spool_id).where(SpoolAssignment.spool_id == Spool.id).exists())
    elif assigned == "unassigned":
        filters.append(~select(SpoolAssignment.spool_id).where(SpoolAssignment.spool_id == Spool.id).exists())

    if q and q.strip():
        filters.extend(spool_search_filters(q, await spool_display_template(db)))

    return filters


async def list_spools(
    db: AsyncSession,
    *,
    include_archived: bool = False,
    filters: list | None = None,
    sort_by: str | None = None,
    condition_values: dict[int, float] | None = None,
    limit: int | None = None,
    offset: int = 0,
    load_k_profiles: bool = True,
    default_order: list | None = None,
) -> list[Spool]:
    """List spools.

    Two paths:

    - **Legacy** (``filters`` omitted — ``None``): historical behaviour,
      byte-for-byte unchanged. ``include_archived`` gates archived rows, fixed
      material/brand/colour ordering, no tiebreak. Every existing caller (the
      bare ``GET /spools`` route, the Cloud Link remote op via
      ``remote_ops._list_spools``) uses exactly this path and must keep
      working unchanged — neither passes ``filters`` or ``sort_by``.
    - **Server-driven** (``filters`` a list — even ``[]``): the paged
      ``GET /spools?page=`` branch. ``filters`` (built by
      :func:`build_spool_filters`) replaces the ``include_archived`` gate
      entirely; ``sort_by`` selects the sort map, falling back to the legacy
      default plus a ``Spool.id`` tiebreak on anything missing/unrecognized —
      see :func:`_spool_order_by`.

    ``limit``/``offset`` page either ordering. ``None`` (the default) keeps
    the historical unbounded behaviour the local HTTP route relies on; the
    Cloud Link remote op always passes a real limit (its answer must fit one
    ws frame — see ``remote_ops._slim_spool``).
    """
    query = select(Spool).options(selectinload(Spool.k_profiles) if load_k_profiles else raiseload(Spool.k_profiles))

    if filters is None:
        if not include_archived:
            query = query.where(Spool.archived_at.is_(None))
        query = query.order_by(*_DEFAULT_ORDER)
    elif default_order and not sort_by:
        # No column asked for: the operator's own order (see ``spool_default_order``).
        query = query.where(*filters).order_by(*default_order)
    else:
        order_clauses, needs_location_join = _spool_order_by(
            sort_by, condition_values, await spool_display_template(db)
        )
        if needs_location_join:
            query = _join_first_assignment(query)
        query = query.where(*filters).order_by(*order_clauses)

    if offset:
        query = query.offset(offset)
    if limit is not None:
        query = query.limit(limit)
    result = await db.execute(query)
    return list(result.scalars().all())


async def count_spools(db: AsyncSession, *, include_archived: bool = False, filters: list | None = None) -> int:
    """How many spools :func:`list_spools` would page over — its ``total``.

    Same two-path split as :func:`list_spools`: ``filters=None`` reproduces
    the historical ``include_archived`` gate; a ``filters`` list (even
    ``[]``) counts under those conditions instead.
    """
    query = select(func.count()).select_from(Spool)
    if filters is None:
        if not include_archived:
            query = query.where(Spool.archived_at.is_(None))
    else:
        query = query.where(*filters)
    return int((await db.execute(query)).scalar_one())


async def list_spool_ids(db: AsyncSession, *, filters: list, limit: int | None = None) -> list[int]:
    """Just the ids of the spools matching ``filters`` — the "Select all N
    matching the filter" feed (task 2, spec §3.4).

    ``filters`` comes from :func:`build_spool_filters` — the SAME list the
    paged query and count consume, so the materialized selection can never
    include a row the list wouldn't show (the whole point of the endpoint;
    the bulk-action invariant stays selection-scoped, explicit ids only).

    Ordered by ``Spool.id`` ascending — deterministic, and no sort map means
    no ``location`` join, so a spool with several assignment rows can never
    duplicate here. ``limit`` exists for the route's sanity cap (it asks for
    cap+1 and refuses when it gets them); ``None`` returns everything.
    """
    query = select(Spool.id).where(*filters).order_by(Spool.id)
    if limit is not None:
        query = query.limit(limit)
    result = await db.execute(query)
    return [int(spool_id) for spool_id in result.scalars().all()]


async def spool_facets(db: AsyncSession, *, filters: list) -> dict[str, list]:
    """Distinct filter-dropdown values over the spools matching ``filters``
    (task 2, spec §3.6 — in practice the route passes only the ``archived``
    tab condition, but taking the shared filters list keeps this on the same
    contract as list/count/ids).

    Five cheap DISTINCT queries, one per dimension — a UNION contortion would
    save round-trips and cost readability for a call that fires once per
    dropdown open. Each mirrors the client derivation it replaces
    (``InventoryPage.tsx:1301-1321``):

    - ``materials`` — plain distinct (the column is NOT NULL; the client
      applied no filtering).
    - ``brands`` — NULL/'' excluded (client ``.filter(Boolean)``).
    - ``categories`` — trimmed first, then NULL/blank excluded (client
      ``.map(c?.trim()).filter(Boolean)`` — ' Prod' and 'Prod' are ONE option).
    - ``catalog_ids`` — distinct non-NULL ids only; the display NAMES stay a
      client concern (it already holds the catalog via ``GET /catalog``).
    - ``colors`` — RAW distinct ``(color_name, rgba)`` pairs; resolution and
      grouping by display name stay client-side where the colour catalog
      lives (``ColorCatalogProvider``). A pair with BOTH sides NULL is
      dropped: it can never be sent back as a filter (the rgba branch
      requires a NULL name AND a concrete rgba) and resolves to nothing.

    Lists come back sorted by the underlying SQL collation for determinism;
    the client re-sorts for display anyway (same stage-C collation deferral
    as the sort map — don't add ``lower()`` here either).
    """
    materials_q = select(Spool.material).where(*filters).distinct().order_by(Spool.material)
    materials = list((await db.execute(materials_q)).scalars().all())

    brands_q = (
        select(Spool.brand).where(*filters, Spool.brand.isnot(None), Spool.brand != "").distinct().order_by(Spool.brand)
    )
    brands = list((await db.execute(brands_q)).scalars().all())

    trimmed_category = func.trim(Spool.category)
    categories_q = (
        select(trimmed_category)
        .where(*filters, Spool.category.isnot(None), trimmed_category != "")
        .distinct()
        .order_by(trimmed_category)
    )
    categories = list((await db.execute(categories_q)).scalars().all())

    trimmed_number = func.trim(Spool.material_number)
    material_numbers_q = (
        select(trimmed_number)
        .where(*filters, Spool.material_number.isnot(None), trimmed_number != "")
        .distinct()
        .order_by(trimmed_number)
    )
    material_numbers = list((await db.execute(material_numbers_q)).scalars().all())

    catalog_ids_q = (
        select(Spool.core_weight_catalog_id)
        .where(*filters, Spool.core_weight_catalog_id.isnot(None))
        .distinct()
        .order_by(Spool.core_weight_catalog_id)
    )
    catalog_ids = [int(cid) for cid in (await db.execute(catalog_ids_q)).scalars().all()]

    colors_q = (
        select(Spool.color_name, Spool.rgba)
        .where(*filters, or_(Spool.color_name.isnot(None), Spool.rgba.isnot(None)))
        .distinct()
        .order_by(Spool.color_name, Spool.rgba)
    )
    colors = [{"color_name": color_name, "rgba": rgba} for color_name, rgba in (await db.execute(colors_q)).all()]

    return {
        "materials": materials,
        "brands": brands,
        "categories": categories,
        "material_numbers": material_numbers,
        "catalog_ids": catalog_ids,
        "colors": colors,
    }


# ── Stats bar — the five cards, aggregated (task 5, 2026-08-29) ─────────────


async def inventory_stats(db: AsyncSession) -> dict[str, Any]:
    """Everything the Inventory stats bar shows, as two aggregate scans.

    The behavioral spec is the client memo this replaces (``const stats`` in
    ``InventoryPage.tsx``, quoted in full in the module docstring of
    ``backend/tests/test_inventory_stats.py``) — it ran over a full-table
    ``all=true`` fetch, the page's last one.

    Every arithmetic piece reuses the expressions the ``lowstock`` list filter
    and the ``filament_low`` notification already share
    (:func:`net_weight_expr`, :func:`_remaining_pct_expr`,
    ``usage_tracker._global_low_stock_threshold``): a stats card that
    disagreed with the filter beside it would be worse than no card.

    Scope per field is deliberately mixed — see ``InventoryStatsResponse``.
    """
    # Local import for the same reason ``build_spool_filters`` takes it
    # locally: usage_tracker is a large module and only this one line needs it.
    from backend.app.services.usage_tracker import _global_low_stock_threshold

    global_threshold = await _global_low_stock_threshold(db)

    is_live = Spool.archived_at.is_(None)
    net = net_weight_expr()  # max(0, label_weight - weight_used)
    # ``Math.max(0, weight_used - (weight_used_baseline ?? 0))``, clamped PER
    # SPOOL: an over-reset row (baseline above the counter — a reset, then an
    # AMS correction downward) must not eat a healthy spool's grams.
    consumed = Spool.weight_used - func.coalesce(Spool.weight_used_baseline, 0.0)
    consumed_clamped = case((consumed < 0, 0.0), else_=consumed)
    # ``s.low_stock_threshold_pct ?? lowStockThreshold`` — NULL means "use the
    # global", not "zero"; the comparison is strict, so a spool sitting exactly
    # on its threshold is not low.
    threshold = func.coalesce(Spool.low_stock_threshold_pct, global_threshold)

    totals = (
        await db.execute(
            select(
                func.count(Spool.id).label("total_spools"),
                func.sum(case((is_live, 1), else_=0)).label("active_spools"),
                func.sum(case((is_live, net), else_=0.0)).label("total_weight_g"),
                func.sum(consumed_clamped).label("total_consumed_g"),
                func.sum(case((is_live & (_remaining_pct_expr() < threshold), 1), else_=0)).label("low_stock_count"),
            )
        )
    ).one()

    material_rows = (
        await db.execute(
            select(
                Spool.material,
                func.count(Spool.id).label("count"),
                func.sum(net).label("remaining_g"),
            )
            .where(is_live)
            .group_by(Spool.material)
        )
    ).all()

    # ``s.material || 'Unknown'`` collapses a blank and a NULL into ONE bucket,
    # so the merge happens here rather than in the GROUP BY (the DB keeps them
    # apart) — the same NULL↔'' collapse the forecast engine does in Python.
    by_material: dict[str, dict[str, Any]] = {}
    for row in material_rows:
        name = row.material or "Unknown"
        bucket = by_material.setdefault(name, {"material": name, "count": 0, "remaining_g": 0.0})
        bucket["count"] += int(row.count or 0)
        bucket["remaining_g"] += float(row.remaining_g or 0.0)

    return {
        "total_spools": int(totals.total_spools or 0),
        "active_spools": int(totals.active_spools or 0),
        "total_weight_g": float(totals.total_weight_g or 0.0),
        "total_consumed_g": float(totals.total_consumed_g or 0.0),
        # Heaviest first — the client sorted at render (``topMaterials``);
        # served pre-sorted so the rule keeps one owner. The material name
        # breaks ties, which the client's stable sort left to insertion order.
        "by_material": sorted(by_material.values(), key=lambda b: (-b["remaining_g"], b["material"])),
        "low_stock_count": int(totals.low_stock_count or 0),
    }


async def stock_by_color(db: AsyncSession) -> list[dict[str, Any]]:
    """What is left on the live spools per material, subtype, stored colour and brand (upstream #3284).

    The colour columns go out raw, as :func:`spool_facets` sends them: which name a spool
    shows is decided with the colour catalogue the page holds, so the page adds up the rows
    of one name. The weight is the stats card's own expression, so the rows add up to it.
    """
    identity = (
        Spool.material,
        Spool.subtype,
        Spool.brand,
        Spool.color_name,
        Spool.rgba,
        Spool.extra_colors,
        Spool.effect_type,
    )
    remaining = func.sum(net_weight_expr()).label("remaining_g")
    rows = await db.execute(
        select(*identity, func.count(Spool.id).label("count"), remaining)
        .where(Spool.archived_at.is_(None))
        .group_by(*identity)
        .order_by(remaining.desc(), func.min(Spool.id))
    )
    return [dict(row._mapping) for row in rows]


# ── Grouped mode — "group similar spools" server-side (task 3, 2026-08-29) ──
#
# ``group_similar=true`` turns the paged list's rows into GROUPS. The group
# key is the EXACT port of the deleted client's ``spoolGroupKey``
# (InventoryPage.tsx:83-87):
#
#     `${material}|${subtype || ''}|${brand || ''}|${color_name || ''}|
#      ${rgba || ''}|${label_weight}`   (lot dropped 2026-09-07)
#
# and the client's CONSUMERS (:1402-1439) are part of the behavioral spec
# too: only unused (``weight_used === 0``) AND unassigned spools are eligible
# to merge — a used or assigned spool always stays its own row, however many
# twins its key has. No case folding and no trimming anywhere in the key —
# the client key had none (and the stage-C collation ruling forbids adding
# any).

# Group weights sort by the totals shown in the header; member-specific
# columns use the representative (the smallest member id). Other keys are
# refused rather than paging groups under an order the caller did not ask for.
GROUP_SORT_KEYS = frozenset(
    {
        "display_name",
        "material",
        "brand",
        "color_name",
        "id",
        "lot",
        "purchase_date",
        "location",
        "label_weight",
        "net",
        "remaining",
    }
)


def _spool_group_key_exprs() -> dict[str, Any]:
    """The 6 group-key columns, keyed by their response-field names.

    - ``material`` / ``label_weight`` — raw (both NOT NULL; the client key
      interpolated them uncoalesced).
    - ``subtype`` / ``brand`` / ``color_name`` / ``rgba`` —
      ``coalesce(col, '')``: the client's ``|| ''`` folds NULL and ``''``
      into ONE key value (pinned by the client's own grouping test), and a
      bare GROUP BY would keep them apart.

    ⚠️ ``lot`` was the 7th key column and is NOT one any more (operator ruling
    2026-09-07). It was included so a purchase bundle's sequential lots stayed
    distinct — but an operator who numbers every spool's lot individually then
    has a key unique per spool, and grouping silently did nothing at all: 168
    spools became 168 groups of one. Lot separation is worth less than grouping
    working. A group may now span lots, which is why it no longer reports one.
    """
    return {
        "material": Spool.material,
        "subtype": func.coalesce(Spool.subtype, ""),
        "brand": func.coalesce(Spool.brand, ""),
        "color_name": func.coalesce(Spool.color_name, ""),
        "rgba": func.coalesce(Spool.rgba, ""),
        "label_weight": Spool.label_weight,
    }


async def inherit_material_number(db: AsyncSession, spool: Spool | dict) -> None:
    """Give a NEW spool the material number its filament already carries.

    The number is the operator's article code for a filament, so a new spool of
    an already-numbered filament should arrive with it (upstream 71d4b2f70).
    "The same filament" is the identity the Filaments page groups by —
    :func:`_spool_group_key_exprs`, NULL and '' alike — never a second notion of
    it. The most recently touched numbered spool decides (newest row on a tie),
    archived ones included: a filament out of stock keeps its number. A number
    the caller gave is never replaced, and an edit never calls this — only the
    create doors do (the form, a bundle, a spool read off a tag). The CSV import
    does not: there a blank cell states "no number".

    ``spool`` is the row about to be added, or the dict it is built from.
    """
    get = spool.get if isinstance(spool, dict) else lambda key: getattr(spool, key, None)
    if (get("material_number") or "").strip() or not get("material"):
        return
    same = [
        expr == (get(key) if key in ("material", "label_weight") else (get(key) or ""))
        for key, expr in _spool_group_key_exprs().items()
    ]
    found = (
        await db.execute(
            select(Spool.material_number)
            .where(Spool.material_number.isnot(None), func.trim(Spool.material_number) != "", *same)
            .order_by(Spool.updated_at.desc(), Spool.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if not found:
        return
    if isinstance(spool, dict):
        spool["material_number"] = found
    else:
        spool.material_number = found


def _spool_group_single_id_expr():
    """The eligibility discriminator, joined into GROUP BY: NULL for a spool
    the client would merge, the spool's own id otherwise. Eligible rows share
    the NULL and group by the key alone; every ineligible row gets a unique
    value and therefore stays a singleton group — including two ineligible
    twins, which the client never merges with each other either. The
    assignment check is the same correlated EXISTS the ``assigned`` filter uses.

    ⚠️ Only a spool LOADED IN A PRINTER is ineligible (operator ruling
    2026-09-10). ``weight_used > 0`` used to exclude as well — a started spool
    was "its own", so a shelf of half-used twins never grouped — but the
    operator wants the shelf grouped whatever the spools' fill, and only the
    ones sitting in a slot kept apart, because those are the ones you need to
    tell from each other. The consequence is that a group's members no longer
    share one remaining weight: ``remaining_total`` / ``weight_used_total``
    in the grouped subquery carry the real sums, and the client must read
    those rather than multiply the representative's figure by the count."""
    assigned = select(SpoolAssignment.spool_id).where(SpoolAssignment.spool_id == Spool.id).exists()
    return case((assigned, Spool.id))


def assert_group_sort_supported(sort_by: str | None) -> None:
    """Raise ``ValueError`` unless ``sort_by`` is valid for grouped mode:
    omitted/empty (→ the default ordering), or one of
    :data:`GROUP_SORT_KEYS` with an ``_asc``/``_desc`` suffix. The route
    calls this up front to turn the refusal into a 400 before any DB work;
    :func:`list_spool_groups` enforces it again for direct callers."""
    if not sort_by:
        return
    key, _, direction = sort_by.rpartition("_")
    if direction not in ("asc", "desc") or key not in GROUP_SORT_KEYS:
        raise ValueError(
            f"sort_by {sort_by!r} is not available in grouped mode – "
            f"use one of {sorted(GROUP_SORT_KEYS)} with _asc/_desc, or omit it"
        )


def _spool_groups_subquery(filters: list):
    """One grouped SELECT shared by list and count: the labeled key columns +
    ``group_count`` + ``rep_id`` (min member id — the representative, per the
    plan's ruling) + the aggregated member ids.

    The member-id aggregate is the one per-dialect branch (the plan's ⚠️):
    PostgreSQL ``array_agg`` returns a real int array, SQLite
    ``group_concat`` a comma-joined string — :func:`_parse_member_ids`
    normalizes both (and sorts, since neither aggregate guarantees an order
    without dialect-specific ordered-aggregate syntax). Branching via
    ``db_dialect.is_postgres`` is the house pattern (archives FTS,
    migrations helpers)."""
    keys = _spool_group_key_exprs()
    member_ids = func.array_agg(Spool.id) if is_postgres() else func.group_concat(Spool.id)
    # Per-member remaining, clamped at zero exactly as the client clamps a
    # single spool's (``Math.max(0, label_weight - weight_used)``) — a spool
    # over-consumed past its label must not pull the group's total negative.
    remaining = case((Spool.label_weight > Spool.weight_used, Spool.label_weight - Spool.weight_used), else_=0)
    return (
        select(
            *(expr.label(name) for name, expr in keys.items()),
            func.count().label("group_count"),
            func.min(Spool.id).label("rep_id"),
            member_ids.label("member_ids"),
            func.sum(remaining).label("remaining_total"),
            func.sum(Spool.weight_used).label("weight_used_total"),
            func.sum(Spool.core_weight).label("core_weight_total"),
            case(
                (func.count(Spool.last_scale_weight) == func.count(), func.sum(Spool.last_scale_weight)),
            ).label("scale_weight_total"),
        )
        .where(*filters)
        .group_by(*keys.values(), _spool_group_single_id_expr())
        .subquery()
    )


def _parse_member_ids(raw) -> list[int]:
    """Normalize the per-dialect member-id aggregate to a sorted int list —
    ascending, same determinism convention as ``list_spool_ids``."""
    if isinstance(raw, str):  # SQLite group_concat: "3,1,2"
        return sorted(int(part) for part in raw.split(","))
    return sorted(int(member_id) for member_id in raw)  # PostgreSQL array_agg


def _spool_group_order_by(sub, sort_by: str | None, template: str | None = None) -> list:
    """ORDER BY over the grouped subquery's output columns (so PostgreSQL
    never has to match grouping expressions), ALWAYS ending in the flat
    list's :func:`spool_tiebreak` over the representative — the joined
    ``Spool`` is the group's min-id member (``rep_id``), and min member ids
    are unique across groups (every spool belongs to exactly one), so grouped
    pages are stable the same way flat pages are.

    Omitted ``sort_by`` mirrors the flat default (material, brand,
    color_name) over the key columns — which are coalesced, so a NULL
    brand/color orders as ``''`` deterministically (the review-finding-5
    convention). ``color_name`` keeps the flat map's ``lower()`` — a
    pre-existing client extractor fold, not a stage-C addition — applied
    OUTSIDE the subquery where no GROUP BY constraint applies."""
    assert_group_sort_supported(sort_by)
    tiebreak = spool_tiebreak(template)

    if not sort_by:
        return [sub.c.material.asc(), sub.c.brand.asc(), sub.c.color_name.asc(), *tiebreak]

    key, _, direction = sort_by.rpartition("_")
    if key == "display_name":
        # Same composite the flat mode's display_name resolves to.
        cols = (sub.c.material, sub.c.brand, sub.c.color_name)
        clauses = [c.asc() for c in cols] if direction == "asc" else [c.desc() for c in cols]
        return [*clauses, *tiebreak]

    if key in {"id", "lot", "purchase_date", "location"}:
        clauses, _ = _spool_order_by(sort_by, template=template)
        return clauses

    label_total = sub.c.label_weight * sub.c.group_count
    expr = {
        "material": sub.c.material,
        "brand": sub.c.brand,
        "color_name": func.lower(sub.c.color_name),
        "label_weight": label_total,
        "net": sub.c.remaining_total,
        "remaining": func.coalesce(sub.c.remaining_total / func.nullif(label_total, 0), 0),
    }[key]
    return [expr.asc() if direction == "asc" else expr.desc(), *tiebreak]


async def list_spool_groups(
    db: AsyncSession,
    *,
    filters: list,
    sort_by: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[dict]:
    """One page of GROUPS for the ``group_similar=true`` list mode.

    ``filters`` (from :func:`build_spool_filters` — the same list every other
    surface consumes) applies BEFORE grouping: a filtered-out spool is
    neither counted nor listed among a group's members. Pagination applies
    over GROUPS, after ordering (``limit``/``offset`` land on the grouped
    query itself).

    Each returned dict carries the key fields (text keys COALESCED — ``''``
    where the column is NULL, because that IS the key value), ``group_count``,
    the COMPLETE sorted
    member ``ids``, and ``representative`` — the min(id) member as an ORM
    ``Spool`` row with ``k_profiles`` eager-loaded, ready for
    ``_spool_to_list_item``. The representative is fetched by joining
    ``Spool`` back onto the grouped subquery in the SAME statement, so a
    concurrently-deleted spool can never leave a group row without its
    representative."""
    sub = _spool_groups_subquery(filters)
    order_clauses = _spool_group_order_by(sub, sort_by, await spool_display_template(db))
    query = (
        select(
            Spool,
            sub.c.material,
            sub.c.subtype,
            sub.c.brand,
            sub.c.color_name,
            sub.c.rgba,
            sub.c.label_weight,
            sub.c.group_count,
            sub.c.member_ids,
            sub.c.remaining_total,
            sub.c.weight_used_total,
            sub.c.core_weight_total,
            sub.c.scale_weight_total,
        )
        .join(sub, Spool.id == sub.c.rep_id)
        .options(selectinload(Spool.k_profiles))
        .order_by(*order_clauses)
    )
    if sort_by in {"location_asc", "location_desc"}:
        query = _join_first_assignment(query)
    if offset:
        query = query.offset(offset)
    if limit is not None:
        query = query.limit(limit)

    rows = (await db.execute(query)).all()
    return [
        {
            "material": row.material,
            "subtype": row.subtype,
            "brand": row.brand,
            "color_name": row.color_name,
            "rgba": row.rgba,
            "label_weight": int(row.label_weight),
            "group_count": int(row.group_count),
            "ids": _parse_member_ids(row.member_ids),
            "remaining_total": float(row.remaining_total or 0),
            "weight_used_total": float(row.weight_used_total or 0),
            "core_weight_total": int(row.core_weight_total or 0),
            "scale_weight_total": row.scale_weight_total,
            "representative": row.Spool,
        }
        for row in rows
    ]


async def count_spool_groups(db: AsyncSession, *, filters: list) -> int:
    """How many groups :func:`list_spool_groups` would page over — grouped
    mode's ``meta.total`` (a count of GROUPS, never of spools), from the same
    grouped subquery the list rides."""
    sub = _spool_groups_subquery(filters)
    return int((await db.execute(select(func.count()).select_from(sub))).scalar_one())


def lock_entered_weight(payload: dict, fields_set: set[str]) -> dict:
    """A used weight entered for a NEW spool is the operator's statement — keep it.

    Only an edit locked the weight, so the AMS remain% sync overwrote what was
    typed at create with its own estimate on the first tray report (upstream
    f7bd06641). An explicit ``weight_locked`` from the client wins.
    """
    if (payload.get("weight_used") or 0) > 0 and "weight_locked" not in fields_set:
        payload["weight_locked"] = True
    return payload


async def update_spool(db: AsyncSession, spool_id: int, spool_data: SpoolUpdate) -> Spool:
    """Update a spool.

    Raises SpoolNotFoundError when spool_id doesn't exist. Lets
    prepare_internal_spool_payload's ValueError propagate — the caller maps both
    to the appropriate response (route -> HTTP 404 / 400).
    """
    # Lazy import: _validate_family_id/_safe_autolink have other callers still in
    # inventory.py, and that module imports this one at module level to call
    # list_spools/update_spool — a top-level import here would be circular.
    from backend.app.api.routes.inventory import _derive_family_from_slicer, _safe_autolink, _validate_family_id

    result = await db.execute(select(Spool).where(Spool.id == spool_id))
    spool = result.scalar_one_or_none()
    if not spool:
        raise SpoolNotFoundError(spool_id)

    update_data = spool_data.model_dump(exclude_unset=True)
    update_data = await prepare_internal_spool_payload(db, update_data, set(spool_data.model_fields_set))
    # Auto-lock weight when user explicitly sets weight_used
    if "weight_used" in update_data and "weight_locked" not in update_data:
        update_data["weight_locked"] = True
    # A drying date set by hand is not the AMS cycle the temperature and hours
    # describe, so they go with it.
    if "last_dried_at" in update_data:
        update_data["last_dried_temp"] = None
        update_data["last_dried_hours"] = None

    # A payload with a slicer code and no family gets its family here, through
    # the one resolver that understands every legacy format — the form used to
    # derive it client-side and got the support families wrong (2026-09-04).
    await _derive_family_from_slicer(db, update_data)
    await _validate_family_id(db, update_data.get("filament_family_id"))
    for field, value in update_data.items():
        setattr(spool, field, value)

    # A weight or threshold corrected by hand may put a loaded spool below its
    # line -- or back above it, which re-arms the announcement.
    if update_data.keys() & {"weight_used", "label_weight", "low_stock_threshold_pct"}:
        from backend.app.services.usage_tracker import warn_if_low_stock_in_slot

        await warn_if_low_stock_in_slot(db, spool)

    await db.commit()
    # Re-link when the family / resolved filament_id changed (or on any save —
    # cheap and keeps links current with the spool's current preset).
    if "filament_family_id" in update_data or "slicer_filament" in update_data:
        await _safe_autolink(db, spool)
    result = await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == spool_id))
    return result.scalar_one()
