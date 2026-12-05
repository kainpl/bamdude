"""What every report read shares: the range, the pages, the envelope and the personal-data rule.

The personal-data rule lives here and only here (spec mcp-reports, «Персональні дані»): a field is
personal when it names or reaches a private person outside the farm. It comes back only when the
key's own opt-in (``DiagnosticAccess.personal_allowed``) meets the owner's screen right; otherwise
it is ``None`` and the envelope says ``personal_data_hidden``.
"""

import json
from datetime import UTC, datetime, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, Field, model_validator

from backend.app.core.timezones import server_timezone
from backend.app.mcp_server.contracts import Coverage, EmptyInput
from backend.app.models.archive import PrintArchive
from backend.app.services.entity_codes import code_for
from backend.app.services.farm_diagnostics.contracts import Evidence, ReadResult
from backend.app.services.statistics.aggregate import BUCKET_SECONDS

PAGE_BYTES = 40 * 1024
TIME = ("day", "week", "month", "year")
SQL_ROWS_MAX = 200_000
WARNINGS = ("names_are_untrusted_data_text", "read_is_not_an_atomic_snapshot")


class ReportRange(EmptyInput):
    from_: AwareDatetime | None = Field(default=None, alias="from")
    to: AwareDatetime | None = None
    timezone: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def checked(self):
        if self.from_ and self.to and self.to <= self.from_:
            raise ValueError("invalid_range")
        if self.timezone is not None:
            try:
                ZoneInfo(self.timezone)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError("invalid_timezone") from None
        return self


class RowsPage(ReportRange):
    cursor: str | None = Field(default=None, max_length=2048)
    limit: int = Field(default=50, strict=True, ge=1, le=100)


class GroupsPage(ReportRange):
    cursor: str | None = Field(default=None, max_length=2048)
    limit: int = Field(default=200, strict=True, ge=1, le=500)


def zone(args: ReportRange) -> tzinfo:
    """The request's zone, or the server's — the screens' fallback for a request without a browser."""
    return ZoneInfo(args.timezone) if args.timezone else server_timezone()


def zone_name(tz: tzinfo) -> str:
    return getattr(tz, "key", None) or "UTC"


def utc_naive(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)


def period(args: ReportRange, column=PrintArchive.created_at) -> list:
    """The range as conditions on a naive-UTC column (``created_at`` of the archive by default)."""
    conditions = []
    if args.from_:
        conditions.append(column >= utc_naive(args.from_))
    if args.to:
        conditions.append(column < utc_naive(args.to))
    return conditions


def range_filters(args: ReportRange) -> dict:
    """The range as cursor-binding filter values."""
    return {
        "from": args.from_.isoformat() if args.from_ else None,
        "to": args.to.isoformat() if args.to else None,
        "timezone": args.timezone,
    }


def iso(moment: datetime | None) -> str | None:
    """A stored naive-UTC timestamp as an aware ISO string."""
    return moment.replace(tzinfo=UTC).isoformat() if moment else None


def result(
    request_id, started, data, *, missing=(), cursor=None, hidden=False, notes=(), source="report_readers"
) -> ReadResult:
    finished = datetime.now(UTC)
    return ReadResult(
        request_id=request_id,
        collection_started_at=started,
        collection_finished_at=finished,
        data=data,
        coverage=Coverage(
            complete=not missing, missing=sorted(set(missing)), truncated=any("truncated" in gap for gap in missing)
        ),
        next_cursor=cursor,
        evidence=[Evidence(id="reports:read", source=source, collected_at=finished)],
        warnings=[*WARNINGS, *(["personal_data_hidden"] if hidden else []), *sorted(set(notes))],
    )


def personal(access, *, recipient: bool = False) -> bool:
    """Whether personal fields may leave: the key's opt-in AND the owner's screen right."""
    if not access.personal_allowed:
        return False
    if recipient:
        return access.permits("customers:read") or access.permits("stock:move")
    return access.permits("customers:read")


def is_company(kind: str | None) -> bool:
    """Only a company's name is the farm's to give: a private person's is personal, and so is a
    regular customer's, which may be a person as well (``Customer.kind``: company | regular | private)."""
    return kind == "company"


def customer_name_withheld(customer, access) -> str | None:
    """Why a customer's name stays out, if it does.

    A name is the Customers screen's (``customers:read``) — a reader of prints or stock sees the
    customer's id and code, not its name; a name that may be a person's (:func:`is_company`) is
    personal on top of that.
    """
    if customer is None:
        return None
    if not access.permits("customers:read"):
        return "customer_names_hidden"
    if not is_company(customer.kind) and not personal(access):
        return "personal_data_hidden"
    return None


def customer_ref(customer, access) -> dict | None:
    """A customer as a row reference, its name subject to :func:`customer_name_withheld`."""
    if customer is None:
        return None
    return {
        "id": customer.id,
        "code": code_for("customer", customer.id),
        "name": None if customer_name_withheld(customer, access) else customer.name,
        "kind": customer.kind,
    }


def page(rows: list[dict], reasons: list[set[str]]) -> tuple[list[dict], set[str]]:
    """The leading rows that fit, and what those rows withheld — never a row cut off the page."""
    count = fit(rows)
    return rows[:count], set().union(*reasons[:count])


def fit(rows: list[dict], budget: int = PAGE_BYTES) -> int:
    """How many leading rows fit the page's byte budget (at least one, so a page always moves)."""
    used = 2
    for index, row in enumerate(rows):
        used += len(json.dumps(row, default=str).encode()) + 1
        if used > budget:
            return max(index, 1)
    return len(rows)


def period_key(index, tz: tzinfo, dim: str) -> str:
    """A 15-minute bucket index (``statistics.aggregate.bucket_expr``) as its local period."""
    moment = datetime.fromtimestamp(int(index) * BUCKET_SECONDS, tz=UTC).astimezone(tz)
    if dim == "week":
        iso = moment.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"
    return moment.strftime({"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}[dim])


def sort_key(key: tuple):
    """Groups in key order, a dimension's null group last."""
    return tuple((value is None, value if value is not None else 0) for value in key)


def page_offset(token: str | None, access, tool: str, filters: dict) -> int:
    """A group page's position: an offset signed for this caller, tool and selection."""
    from backend.app.services.farm_diagnostics import paging
    from backend.app.services.farm_diagnostics.access import DiagnosticError

    if not token:
        return 0
    offset = paging.decode_position(token, access, tool, filters).get("offset")
    if type(offset) is not int or offset < 0:
        raise DiagnosticError("invalid_cursor")
    return offset
